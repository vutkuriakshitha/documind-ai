// Hero animation. Pages float, a scan line finds the text, table and chart, the blocks lift out
// and join into one cited answer. Every frame is a pure function of time, so it can be paused,
// replayed, or shown as a still for people who prefer reduced motion.
import { $, el, reducedMotion } from "./ui.js";

const CYCLE = 13.4; // seconds
const INTRO = 1.2; // pages arrive once, then the loop runs from here to the end of the cycle
const STILL = 10; // the frame shown when motion is reduced
const PAGE_RATIO = 1.415; // height over width of the sample pages
const PAGE_SHOWN = 0.8; // the empty foot of each page is cropped away

const IMG = (n) => `/static/img/pages/clinical_trial_report-${n}.webp`;
// Boxes are fractions of the whole page: the block that lifts out, and the evidence inside it.
const BLOCKS = [
  { kind: "table", label: "Table", page: 1, box: [0.1042, 0.41241, 0.8958, 0.52167], marks: [[0.1042, 0.4397, 0.8958, 0.46704]] },
  { kind: "chart", label: "Chart", page: 2, box: [0.1042, 0.15511, 0.8958, 0.46627], marks: [[0.67051, 0.22721, 0.82028, 0.44984]] },
  { kind: "scan", label: "Text", page: 3, box: [0.1, 0.11, 0.8, 0.385], marks: [[0.12644, 0.21719, 0.75802, 0.23415], [0.12765, 0.24968, 0.46763, 0.26451]] },
];
const QUESTION = "Did Glucora work, and was it well tolerated?";
const ANSWER = "HbA1c fell by *1.6 points* at 20 mg [1], more than in any other arm [2]. Nausea affected *12%* of patients [3].";

const LAYOUTS = {
  wide: {
    width: 720, height: 640, page: 252,
    home: [{ x: -226, y: 14, rz: -7, ry: 15 }, { x: 0, y: -34, rz: 0.8, ry: 0 }, { x: 226, y: 22, rz: 7, ry: -15 }],
    away: [{ x: -262, y: -168, rz: -15, ry: 8, s: 0.82 }, { x: 96, y: -236, rz: 6, ry: -4, s: 0.78 }, { x: 266, y: 150, rz: 14, ry: -8, s: 0.82 }],
  },
  narrow: {
    width: 380, height: 500, page: 150,
    home: [{ x: -112, y: -34, rz: -8, ry: 12 }, { x: 4, y: 62, rz: 2, ry: 0 }, { x: 114, y: -44, rz: 7, ry: -12 }],
    away: [{ x: -128, y: -168, rz: -14, ry: 6, s: 0.84 }, { x: 24, y: -196, rz: 4, ry: 0, s: 0.78 }, { x: 134, y: 166, rz: 13, ry: -6, s: 0.84 }],
  },
};

// ------------------------------------------------------------------ maths
const clamp = (v, a = 0, b = 1) => Math.min(b, Math.max(a, v));
const span = (t, from, to) => clamp((t - from) / (to - from));
const mix = (a, b, k) => a + (b - a) * k;
const outCubic = (k) => 1 - (1 - k) ** 3;
const inOut = (k) => (k < 0.5 ? 4 * k ** 3 : 1 - (-2 * k + 2) ** 3 / 2);
const outBack = (k) => 1 + 2.2 * (k - 1) ** 3 + 1.2 * (k - 1) ** 2;
const REST = { x: 0, y: 0, z: 0, rx: 0, ry: 0, rz: 0, s: 1 };
const blend = (a, b, k) => Object.fromEntries(Object.keys(REST).map((key) => [key, mix(a[key] ?? REST[key], b[key] ?? REST[key], k)]));
const css = (p) => `translate3d(${p.x.toFixed(2)}px, ${p.y.toFixed(2)}px, ${p.z.toFixed(2)}px) rotateX(${p.rx.toFixed(3)}deg) rotateY(${p.ry.toFixed(3)}deg) rotateZ(${p.rz.toFixed(3)}deg) scale(${p.s.toFixed(4)})`;

/** Where a point on a posed plane ends up in the scene. Matches the order of the CSS transform. */
function carry(pose, px, py) {
  const [rx, ry, rz] = [pose.rx, pose.ry, pose.rz].map((d) => (d * Math.PI) / 180);
  let x = px * pose.s, y = py * pose.s, z = 0;
  [x, y] = [x * Math.cos(rz) - y * Math.sin(rz), x * Math.sin(rz) + y * Math.cos(rz)];
  [x, z] = [x * Math.cos(ry) + z * Math.sin(ry), -x * Math.sin(ry) + z * Math.cos(ry)];
  [y, z] = [y * Math.cos(rx) - z * Math.sin(rx), y * Math.sin(rx) + z * Math.cos(rx)];
  return { ...pose, x: pose.x + x, y: pose.y + y, z: pose.z + z };
}

const inside = ([x0, y0, x1, y1], [a0, b0, a1, b1], pad = 0) => {
  const w = a1 - a0, h = b1 - b0;
  return { left: `${((x0 - a0) / w) * 100 - pad}%`, top: `${((y0 - b0) / h) * 100}%`, width: `${((x1 - x0) / w) * 100 + 2 * pad}%`, height: `${((y1 - y0) / h) * 100}%` };
};

export class Hero {
  constructor(stage, toggle) {
    this.stage = stage;
    this.toggle = toggle;
    this.pointer = { x: 0, y: 0, tx: 0, ty: 0 };
    this.build();
    this.measure();
    new ResizeObserver(() => { this.measure(); this.render(this.time); }).observe(stage);

    this.time = 0;
    this.paused = false;
    this.visible = true;
    this.reduced = matchMedia("(prefers-reduced-motion: reduce)");
    this.reduced.addEventListener("change", () => this.sync());
    new IntersectionObserver(([entry]) => { this.visible = entry.isIntersecting; this.sync(); }, { threshold: 0.05 }).observe(stage);
    document.addEventListener("visibilitychange", () => this.sync());
    toggle.addEventListener("click", () => { this.paused = !this.paused; this.sync(); });
    if (matchMedia("(hover: hover)").matches) {
      addEventListener("pointermove", (e) => {
        this.pointer.tx = (e.clientX / innerWidth - 0.5) * 2;
        this.pointer.ty = (e.clientY / innerHeight - 0.5) * 2;
      }, { passive: true });
    }
    // Start when the pages are ready to draw, so that nothing pops in half way through.
    Promise.all(this.pages.map((p) => p.img.decode().catch(() => {}))).then(() => {
      stage.classList.add("ready");
      this.sync();
    });
  }

  // ---------------------------------------------------------------- building
  build() {
    this.pages = BLOCKS.map((b, i) => {
      const shown = [0, 0, 1, PAGE_SHOWN];
      const img = el("img", { src: IMG(b.page), alt: "", decoding: "async", draggable: false });
      const hole = el("i.hole", { style: inside(b.box, shown) });
      const outline = el("i.outline", { style: inside(b.box, shown, 0.8) });
      return { img, hole, outline, node: el("div.h-page", { data: { n: i } }, img, hole, outline) };
    });
    this.beam = el("div.h-beam");
    this.words = [];
    const answer = el("p.a");
    for (const token of ANSWER.match(/\[\d\][.,]?|\*[^*]+\*|\S+/g)) {
      const cite = token.match(/^\[(\d)\]([.,]?)$/);
      const parts = cite ? [el("span.cite", {}, cite[1])] : token.replaceAll("*", "").split(" ").map((w) => el(token.startsWith("*") ? "b" : "span", {}, w));
      parts.forEach((node) => {
        // Punctuation after a citation stays on the same line as it, and appears with it.
        const mark = cite?.[2] && el("span", {}, cite[2]);
        this.words.push({ node, mark, cite: Boolean(cite), shown: null });
        answer.append(cite ? el("span.keep", {}, node, mark) : node, " ");
      });
    }
    this.slots = BLOCKS.map((b) => el(`div.slot.${b.kind}`, { style: { "aspect-ratio": String(this.ratio(b)), "flex-grow": String(this.ratio(b)) } }));
    this.card = el("div.h-card", {}, el("p.q", {}, QUESTION), answer, el("div.slots", {}, this.slots[0], el("div.pair", {}, this.slots[1], this.slots[2])));
    this.blocks = BLOCKS.map((b, i) => {
      const [x0, y0, x1, y1] = b.box;
      const img = el("img", { src: IMG(b.page), alt: "", draggable: false, style: { width: `${100 / (x1 - x0)}%`, left: `${(-x0 / (x1 - x0)) * 100}%`, top: `${(-y0 / (y1 - y0)) * 100}%` } });
      const marks = b.marks.map((m) => el("i.mark", { style: inside(m, b.box) }));
      const tag = el("span.tag", {}, b.label);
      const badge = el("span.badge", {}, String(i + 1));
      return { ...b, marks, tag, badge, node: el(`div.h-block.${b.kind}`, {}, el("div.crop", {}, img, marks), tag, badge) };
    });
    this.scene = el("div.h-scene", {}, this.pages.map((p) => p.node), this.beam, this.card, this.blocks.map((b) => b.node));
    this.stage.append(this.scene);
  }

  ratio({ box: [x0, y0, x1, y1] }) {
    return (x1 - x0) / ((y1 - y0) * PAGE_RATIO);
  }

  measure() {
    const width = this.stage.clientWidth || 720;
    const narrow = width < 540;
    this.layout = narrow ? LAYOUTS.narrow : LAYOUTS.wide;
    const { width: w, height: h, page } = this.layout;
    this.stage.dataset.layout = narrow ? "narrow" : "wide";
    const scale = Math.min(width / w, 1.12);
    this.stage.style.height = `${h * scale}px`;
    this.scene.style.width = `${w}px`;
    this.scene.style.height = `${h}px`;
    this.scene.style.transform = `translateX(${(-w * scale) / 2}px) scale(${scale})`;
    this.pageHeight = page * PAGE_RATIO * PAGE_SHOWN;
    for (const p of this.pages) {
      p.node.style.width = `${page}px`;
      p.node.style.height = `${this.pageHeight}px`;
      p.node.style.margin = `${-this.pageHeight / 2}px 0 0 ${-page / 2}px`;
    }
    const cardW = this.card.offsetWidth, cardH = this.card.offsetHeight;
    this.card.style.margin = `${-cardH / 2}px 0 0 ${-cardW / 2}px`;
    this.blocks.forEach((b, i) => {
      const slot = this.slots[i];
      b.w = slot.offsetWidth;
      b.h = slot.offsetHeight;
      b.slot = { x: slot.offsetLeft + b.w / 2 - cardW / 2, y: slot.offsetTop + b.h / 2 - cardH / 2 };
      b.node.style.width = `${b.w}px`;
      b.node.style.height = `${b.h}px`;
      b.node.style.margin = `${-b.h / 2}px 0 0 ${-b.w / 2}px`;
      const [x0, y0, x1, y1] = b.box;
      b.on = { x: ((x0 + x1) / 2 - 0.5) * page, y: ((y0 + y1) / 2 - PAGE_SHOWN / 2) * page * PAGE_RATIO, s: ((x1 - x0) * page) / b.w };
    });
  }

  // ---------------------------------------------------------------- clock
  sync() {
    const still = this.reduced.matches;
    const run = !still && !this.paused && this.visible && !document.hidden && this.stage.classList.contains("ready");
    this.toggle.hidden = still;
    this.toggle.setAttribute("aria-label", this.paused ? "Play animation" : "Pause animation");
    $("use", this.toggle).setAttribute("href", `/static/img/icons.svg#${this.paused ? "play" : "pause"}`);
    cancelAnimationFrame(this.frame);
    if (still) return this.render(STILL);
    if (!run) return;
    let last = performance.now();
    const tick = (now) => {
      this.time += Math.min(0.05, (now - last) / 1000);
      last = now;
      if (this.time >= CYCLE) this.time = INTRO + (this.time - CYCLE);
      this.render(this.time);
      this.frame = requestAnimationFrame(tick);
    };
    this.frame = requestAnimationFrame(tick);
  }

  // ---------------------------------------------------------------- one frame
  render(t = 0) {
    const { layout, pointer: p } = this;
    p.x += (p.tx - p.x) * 0.06;
    p.y += (p.ty - p.y) * 0.06;
    const drift = t * ((2 * Math.PI) / (CYCLE - INTRO)); // completes whole turns in a loop, so there is no jump

    const scan = inOut(span(t, 1.3, 3.3));
    const recede = inOut(span(t, 4.3, 5.7)) * (1 - inOut(span(t, 11.9, 13.2)));
    const cardIn = outCubic(span(t, 4.7, 5.6)) * (1 - inOut(span(t, 11.7, 12.5)));

    // Pages
    const poses = this.pages.map((page, i) => {
      const enter = outCubic(span(t, i * 0.13, 0.85 + i * 0.13));
      const bob = Math.sin(drift * 2 + i * 2.1);
      const home = { ...REST, ...layout.home[i] };
      home.y += bob * 7;
      home.rx = 4 + Math.cos(drift * 2 + i * 1.7) * 2;
      home.ry += Math.sin(drift + i) * 2.5;
      home.rz += Math.sin(drift + i * 1.3) * 0.8;
      const away = { ...REST, z: -120, ...layout.away[i] };
      away.y += bob * 9;
      away.rz += Math.sin(drift + i) * 1.4;
      const pose = blend(home, away, recede);
      const depth = 10 + i * 5;
      pose.x += p.x * depth;
      pose.y += p.y * depth * 0.7 + (1 - enter) * 190;
      pose.ry += p.x * 3;
      pose.rx += -p.y * 3 + (1 - enter) * 34;
      page.node.style.transform = css(pose);
      page.node.style.opacity = (enter * mix(1, 0.62, recede)).toFixed(3);
      return pose;
    });

    // Scan line
    const reach = this.pageHeight / 2 + 62;
    const beamY = mix(-reach, reach, scan);
    this.beam.style.transform = `translate3d(0, ${beamY.toFixed(1)}px, 0)`;
    this.beam.style.opacity = (Math.sin(Math.PI * clamp(span(t, 1.25, 3.4))) ** 0.45 || 0).toFixed(3);

    // Card
    const cardPose = { ...REST, x: p.x * -7, y: mix(46, 0, cardIn) + Math.sin(drift * 2) * 4 * cardIn - p.y * 5, rx: mix(16, 0, cardIn) + p.y * 1.4, ry: -p.x * 2, s: mix(0.9, 1, cardIn) };
    this.card.style.transform = css(cardPose);
    this.card.style.opacity = cardIn.toFixed(3);

    // Blocks: found on the page, lifted off it, flown to the card, then returned
    const back = inOut(span(t, 11.8, 13.1));
    this.blocks.forEach((b, i) => {
      const on = { ...carry(poses[i], b.on.x, b.on.y), s: poses[i].s * b.on.s };
      const foundAt = (on.y + reach - 20) / (2 * reach); // when the scan line gets here
      const found = span(scan, foundAt, foundAt + 0.09);
      const gone = span(t, 12.9, 13.35);
      const lift = outBack(span(t, 3.45 + i * 0.14, 4.35 + i * 0.14)) * (1 - back);
      const fly = inOut(span(t, 4.55 + i * 0.2, 5.75 + i * 0.2)) * (1 - back);
      const raised = { ...on, x: on.x * 1.04, y: on.y - 20, z: on.z + 70, rx: on.rx * 0.4, ry: on.ry * 0.4, rz: on.rz * 0.4, s: on.s * 1.14 };
      const docked = { ...carry(cardPose, b.slot.x, b.slot.y), s: cardPose.s };
      const pose = blend(blend(on, raised, lift), docked, fly);
      const arc = Math.sin(Math.PI * fly);
      pose.y -= arc * 46;
      pose.z += arc * 60;
      pose.rz += arc * [-5, 3, 6][i];
      b.node.style.transform = css(pose);
      b.node.style.opacity = found > 0 && gone < 1 ? 1 : 0;
      b.node.style.setProperty("--lift", (clamp(lift) * (1 - fly)).toFixed(3));
      const tag = outBack(clamp(found)) * (1 - span(fly, 0.55, 0.8));
      b.tag.style.transform = `scale(${(Math.max(0, tag) / Math.max(0.5, pose.s)).toFixed(3)})`;
      const badge = outBack(span(t, 6 + i * 0.2, 6.35 + i * 0.2)) * (1 - span(t, 11.6, 11.9));
      b.badge.style.transform = `scale(${Math.max(0, badge).toFixed(3)})`;
      const ink = inOut(span(t, 8 + i * 0.35, 8.6 + i * 0.35)) * (1 - span(t, 11.6, 11.9));
      b.marks.forEach((m, k) => { m.style.transform = b.kind === "chart" ? `scaleY(${ink.toFixed(3)})` : `scaleX(${clamp(ink * b.marks.length - k).toFixed(3)})`; });
      const { outline, hole } = this.pages[i];
      outline.style.opacity = (clamp(found * 2) * (1 - clamp(lift * 1.6)) * (1 - gone)).toFixed(3);
      outline.style.transform = `scale(${mix(1.12, 1, outCubic(clamp(found))).toFixed(3)})`;
      hole.style.opacity = clamp(lift * 3).toFixed(3);
    });

    // Answer, word by word
    const words = span(t, 6, 7.9) * (this.words.length + 2.4);
    this.words.forEach((w, i) => {
      const k = outCubic(clamp((words - i) / 2.4));
      if (k === w.shown) return;
      w.shown = k;
      w.node.style.opacity = k.toFixed(3);
      if (w.mark) w.mark.style.opacity = k.toFixed(3);
      w.node.style.transform = w.cite ? `scale(${mix(0.4, 1, outBack(k)).toFixed(3)})` : `translateY(${((1 - k) * 7).toFixed(2)}px)`;
    });
  }
}

export const startHero = (stage, toggle) => {
  const hero = new Hero(stage, toggle);
  if (reducedMotion()) hero.render(STILL);
  return hero;
};
