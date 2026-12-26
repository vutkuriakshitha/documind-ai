# Architecture and decisions

This page explains how DocuMind is built, why each part was chosen, what the choice costs, and what I would change at a larger size.

## The path of a document

1. **Upload.** The web server checks the type, size and limits, stores the file in PostgreSQL and adds the document to a queue, which is a status column in the `documents` table. The request returns at once.
2. **Claim.** A background worker on any server takes the next document. It writes a lease time with a conditional `UPDATE`, so two servers never process the same file. If a server stops halfway, the lease runs out after five minutes and another one takes over. A file that fails three times is marked as failed.
3. **Read.** Pages are read one at a time, and pictures wait on disk instead of in memory, so a 400-page file needs hardly more memory than a short one. Digital pages are read with PyMuPDF. Pages without a text layer go through OCR. Tables keep their rows and headers. The values printed on bar charts are paired with their labels, and charts in Word and PowerPoint files are read from the data stored inside them.
4. **Split.** Text is cut at sentence borders into passages of about 160 words with 30 words of overlap. Tables are cut between rows, and every part repeats the header.
5. **Embed.** MiniLM turns each passage into 384 numbers that stand for its meaning. The model is stored as 8-bit ONNX, takes 23 MB and runs on a CPU. Texts are embedded one at a time: the 8-bit model scales its numbers for each batch, so in a batch a vector would depend on its neighbours, and on a CPU batching saves nothing.
6. **Save.** Passages, their words and their vectors are written in one transaction, so a document is either fully searchable or not at all.

## The path of a question

1. The question is embedded with the same model.
2. One SQL query scores every passage in the visitor's library twice: cosine distance for meaning, and BM25 for exact words.
3. Reciprocal rank fusion merges the two rankings. It uses positions instead of scores, because a cosine distance and a BM25 score can't be compared directly.
4. A relevance gate removes weak matches. If nothing is left, the answer is that the documents don't cover the question.
5. Maximal marginal relevance picks passages that add something new.
6. The answer builder quotes the best sentences, rows and chart points, each with a citation, and streams them with server-sent events.

## Decisions

### PostgreSQL with pgvector, not a separate vector database

Accounts, chats, files, the queue and the vectors are in one database. A document and its vectors are saved or deleted in the same transaction, and one connection string is the only thing to set up. A dedicated vector database is faster with many millions of vectors in a single collection. That isn't the shape of this data: many small private libraries.

### Exact vector search, not an HNSW index

Every search is limited to one person's documents first, so PostgreSQL compares a few hundred or a few thousand vectors. That takes 8 ms for 500 passages and 54 ms for 7,000, and it never misses a result. An approximate index looks through everybody's vectors and applies the owner filter to what it finds, so it can lose good matches from a small library. The time grows with the size of one library, so an index becomes worthwhile when a single library holds tens of thousands of passages.

### Meaning and exact words together

Vectors find "How did the drug affect blood sugar?" in a passage about HbA1c. BM25 finds product codes, names and numbers, which vectors blur.

Each passage stores its words as JSON, such as `{"glucora": 3}`. The first version stored a plain list of words. The load test showed that counting words in those lists took 90% of the search time, and the change made searches 2.5 to 4 times faster.

### Quoted answers by default

Without a language model, the answer is put together from exact passages. It costs nothing, needs no key, takes a fraction of a second and can't invent facts. The price is less fluent text and no reasoning over several passages. When a language model is configured it writes the answer from the same passages, and the quoted answer stays as the fallback.

### A queue in the database, not Redis or Kafka

Reading a scan can take many seconds, so it can't happen inside the upload request. The queue needs to survive restarts and be shared by servers. PostgreSQL already does both. A message broker would add a service to run and watch, and would help only at thousands of documents a minute.

### Files in the database, with a local cache

Free web servers lose their disk when they restart, and with several servers a file on one disk is invisible to the others. Files are therefore stored in PostgreSQL and each server keeps recently used ones on disk. Object storage such as S3 is the better home for large amounts of files. Only `files.py` would change.

### Signed-in sessions in the database, not JWT

A session is a random token in an `HttpOnly` cookie, and the database stores its hash. Logging out, "log out other devices" and deleting an account really end the session, which a JWT can't do before it expires. Each server remembers a checked session for 60 seconds to save queries, so on other servers a log-out can take up to a minute to arrive.

### Password reset by email, through a web API

Free hosts block the ports for SMTP, so messages go to Brevo as HTTPS requests. A reset link holds 256 random bits, and the database stores only their hash. It works once, for 30 minutes. The secret follows a `#`, which browsers don't send to servers, so it never appears in a log. The site answers the same whether or not an address has an account. Using a link ends every session and API key, because email addresses aren't confirmed at sign-up and somebody else may have opened the account.

The price is one more service, and without a domain of our own some messages may land in spam. Installations without an email key give each account a recovery code instead.

### SQLite for one person, PostgreSQL for a website

Someone who runs DocuMind on a laptop shouldn't have to install a database. `db.py` offers one small interface over both, and the whole test suite runs on each.

### No frontend framework

The pages use plain JavaScript modules and CSS. There is no build step, the first visit loads quickly, and nothing comes from another site. For a larger team, React and TypeScript would give stronger structure.

## Scaling

| Limit reached first | What to do |
| --- | --- |
| CPU of the web server (embedding the question) | Add web servers. Nothing is stored on them. Three servers gave three times the answers of one. |
| Long OCR jobs slow down answers | Run some servers only as workers. The queue already allows it. |
| Database connections | Each server keeps at most five and shares them between requests. A pooler such as PgBouncer allows many servers. |
| Database size | Move files to object storage, then partition `chunks` by workspace. |
| One very large library | Add an HNSW index for libraries of that size. |

What protects a busy server: at most eight answers are computed at once and forty wait. After that the server replies "busy, try again" with a `Retry-After` header instead of slowing down for everyone. Answers to repeated questions come from memory. The queue reads one document per person at a time, for two people at once, so one person's fifty files or hundred-page scan don't hold up another person's short file.

Rate limits are counted on each server, so with three servers a visitor could reach three times the limit. A shared counter in Redis would make them exact.

## Known limits

- MiniLM understands English best.
- Quoted answers don't calculate or combine facts from several places. A language model does that better.
- Chart values are read from bar charts with printed numbers and from charts in Office files. Other charts are searchable by their caption and the text around them.
- OCR quality depends on the scan, and handwriting is not supported.
