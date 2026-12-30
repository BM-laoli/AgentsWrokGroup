const palette = [
  ["#e5e8ff", "#6971f4", "#31358b"],
  ["#ffebd0", "#ff994d", "#b44725"],
  ["#fce0ee", "#ed78a4", "#993769"],
  ["#d5f4e9", "#29b894", "#096857"],
  ["#dff3ff", "#55b7ed", "#126299"],
  ["#ffefbe", "#f1b932", "#996515"],
  ["#eadfff", "#a67df1", "#6936ab"],
  ["#fdded7", "#f47660", "#ac382a"],
];
function bot(i, size = 36) {
  const [bg, c, d] = palette[i];
  const hat = [
    '<path d="M18 19V12h12v7M34 19V9h12v10"/>',
    '<path d="M9 33 8 9 28 20M55 33 56 9 36 20"/>',
    '<circle cx="18" cy="18" r="10"/><circle cx="46" cy="18" r="10"/>',
    '<path d="M30 20Q12 18 13 6Q26 3 30 20M31 20Q33 2 51 7Q48 21 31 20"/>',
    '<path d="M10 37Q-1 21 4 14L17 26M54 37Q65 21 60 14L47 26"/>',
    '<path d="M17 22 13 7 26 14 33 4 41 14 53 9 48 24"/>',
    '<path d="M28 20 37 6H24L17 24M40 20 49 6H39L30 24"/>',
    '<circle cx="32" cy="11" r="7"/><rect x="29" y="10" width="6" height="12"/>',
  ][i];
  return `<svg aria-hidden="true" width="${size}" height="${size}" viewBox="0 0 64 64" style="flex:none;border-radius:31%;background:${bg}"><g fill="${c}">${hat}<rect x="7" y="17" rx="${[15, 18, 23, 19][i % 4]}" width="50" height="39"/></g><rect x="13" y="26" width="38" height="23" rx="11.5" fill="${d}"/><g fill="white"><rect x="22" y="32" width="5" height="10" rx="2.5"/><rect x="37" y="32" width="5" height="10" rx="2.5"/></g></svg>`;
}
const me = (w = 35) =>
  `<svg width="${w}" height="${w}" viewBox="0 0 60 60" style="flex:none;border-radius:50%" aria-hidden="true"><rect width="60" height="60" fill="#c6dbfe"/><path fill="#253148" d="M7 60Q9 46 29 46T53 60"/><rect x="25" y="37" width="10" height="15" rx="5" fill="#f2b68c"/><path fill="#ffdbb0" d="M13 29Q13 9 30 9T47 29Q53 35 44 36Q41 46 30 46T16 36Q7 34 13 29"/><path d="M14 31Q4 15 19 12Q23 2 43 10L49 7 46 15Q52 21 46 31L41 21Q25 27 20 21Z" fill="#202739"/><path d="M16 29h12q0 9-6 8t-6-8m12 2h4m0-2h12q0 9-6 8t-6-8" fill="none" stroke="#202739" stroke-width="2"/><path d="M27 40q3 3 6 0" fill="none" stroke="#9e5944"/></svg>`;
const repeat = (n, fn) => Array.from({ length: n }, (_, i) => fn(i)).join("");
const brand = `<div class="logo"><svg width="32" height="32" viewBox="0 0 40 40" aria-hidden="true">${repeat(7, (i) => `<rect x="16" y="1" width="9" height="19" rx="4.5" transform="rotate(${(i * 360) / 7} 20 20) rotate(28 20 10)" fill="#5159ed"/>`)}<circle cx="20" cy="20" r="4" fill="white"/></svg>Orbit</div>`;
let artId = 0;
const titles = ["Fuji", "Amalfi", "Alps"];
function art(n, hero = false) {
  let seed = 27;
  const rand = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
  const id = "art" + ++artId;
  const [sky, horizon, water, sun] = [
    ["#2679d7", "#b4e5ee", "#1279ba", "#ffe29d"],
    ["#ef8071", "#ffdc9b", "#2c929c", "#fff4c9"],
    ["#259e9c", "#ffedb6", "#81b977", "#fff5b3"],
  ][n];
  const gradient = (key, a, b) =>
    `<linearGradient id="${key + id}" x2="0" y2="1"><stop stop-color="${a}"/><stop offset="1" stop-color="${b}"/></linearGradient>`;
  const path = (fill, d) => `<path fill="${fill}" d="${d}"/>`;
  const circle = (x, y, r, fill) =>
    `<circle cx="${x}" cy="${y}" r="${r}" fill="${fill}"/>`;
  const birds = repeat(
    5,
    (i) =>
      `<path transform="translate(${305 + rand() * 148} ${154 + rand() * 73}) scale(${rand() * 0.7 + 0.38})" fill="#203d5c" d="M0 0q12 0 16 4 6-7 16-8Q22-1 16 9Q10 3 0 0"/>`,
  );
  const clouds = repeat(
    4,
    (i) =>
      `<g transform="translate(${[0, 485, -87, 520][i]} ${[222, 260, 290, 146][i]})" fill="#fffae7" opacity=".87">${repeat(24, (j) => `<ellipse cx="${j * 12}" cy="${-rand() * 14}" rx="${12 + rand() * 42}" ry="${rand() * Math.sin((Math.PI * j) / 24) * 43 + 6}"/>`)}<path d="M-100 0H370L40 13Z"/></g>`,
  );
  const hill = (color, y, slope, noise) =>
    path(
      color,
      "M-5 820 " +
        repeat(
          110,
          (i) =>
            `L${i * 7 - 5} ${y + i * slope + Math.sin(i * 0.15) * 10 - rand() * noise}`,
        ) +
        "V820Z",
    );
  const sea =
    path("url(#sea" + id + ")", "M0 385h720v430H0Z") +
    repeat(
      170,
      () =>
        `<rect x="${rand() * 720}" y="${391 + rand() * 205}" width="${1 + rand() * 64}" height="${rand() * 3}" fill="#fffbc7" opacity="${rand() * 0.7}"/>`,
    );
  const sail = (x, y, s) =>
    `<g transform="translate(${x} ${y}) scale(${s})"><path d="M-23 0H22L15 6H-16Z" fill="#2b435a"/><path fill="#fff4d2" d="M-2-57V-4H-20ZM2-47 19-5H2Z"/></g>`;
  const train = `<g transform="translate(-33,571) rotate(-4)">${repeat(5, (i) => `<g transform="translate(${i * 185} 0)"><rect x="5" y="-5" width="170" height="10" rx="5" fill="#294158"/><rect width="182" height="63" rx="7" fill="#f7ecd4"/><path fill="#e33f29" d="M0 9H182V42H0ZM0 49H182V60H0Z"/>${repeat(8, (j) => `<rect x="${j * 21 + 8}" y="14" width="17" height="24" rx="2" fill="#183957"/><rect x="${j * 21 + 8}" y="14" width="17" height="8" fill="#53899f"/>`)}</g>`)}<path fill="#172e40" d="M0 61H900V86H0Z"/></g>`;
  const poles = `<g stroke="#16384c" fill="none"><path stroke-width="8" d="M155 362V637M650 340V623"/><path stroke-width="5" d="M128 379H190M120 402H222M610 363H690"/><path stroke-width="2" d="M-40 365Q70 397 155 379Q341 448 650 363L730 376M-20 374L155 402Q350 462 650 365L730 356M-40 415L155 421Q364 481 650 385L730 390"/></g>`;
  const flowers = repeat(175, () => {
    let x = rand() * 720,
      y = 625 + rand() * 183,
      r = rand() * 9 + 2;
    return `<g transform="translate(${x} ${y})"><path d="M0 0l8 78" stroke="#78984b" stroke-width="2"/>${circle(0, 0, r, ["#ffd237", "#fff7ce", "#ff9f24"][Math.floor(rand() * 3)])}${circle(1, 1, r * 0.4, "#cf7820")}</g>`;
  });
  const scenes = [
    path(
      "#426399",
      "M-20 403Q208 351 314 220L350 219 361 224 385 222Q480 339 750 393V420H-20Z",
    ) +
      path(
        "#7198be",
        "M0 390L208 335 322 234 213 361 348 242 309 316 386 263 597 381Z",
      ) +
      path(
        "#fff7e9",
        "M203 317Q269 279 314 220L350 219 361 224 385 222 467 305 385 255 411 299 365 256 354 274 349 249 278 322 311 261Z",
      ) +
      hill("#376d89", 380, 0.11, 15) +
      sea +
      sail(460, 458, 0.86) +
      sail(535, 419, 0.48) +
      hill("#185268", 439, 1.9, 23) +
      hill("#1e6c59", 606, -1.3, 38) +
      poles +
      train +
      hill("#164844", 650, -0.38, 56) +
      flowers,
    path(
      "#b56c69",
      "M0 311L54 304 145 369 258 379 314 410H0ZM720 232 516 345 336 396H720Z",
    ) +
      sea +
      sail(310, 520, 1.8) +
      sail(218, 442, 0.65) +
      hill("#265568", 785, -4.1, 21) +
      repeat(55, () => {
        let x = 420 + rand() * 300,
          y = 668 - (x - 420) * 0.95 + rand() * 150;
        return `<g transform="translate(${x} ${y})"><rect width="47" height="63" fill="${rand() < 0.5 ? "#ffd48b" : "#fff2d9"}"/><path fill="#d24e36" d="M-4 0L14-16H40L51 0Z"/><path fill="#765958" d="M7 9h8v15H7ZM24 9h8v15h-8ZM7 32h8v15H7Z"/></g>`;
      }) +
      hill("#11545b", 668, 0.17, 47) +
      flowers,
    path(
      "#356376",
      "M0 366 134 267 221 356 362 169 457 287 510 244 752 404V550H0Z",
    ) +
      path(
        "#fff7de",
        "M47 335L134 267 196 331 141 304 130 327 116 301ZM219 358L362 169 457 287 510 244 586 298 502 276 465 320 406 285 425 353 359 241 342 289 314 279Z",
      ) +
      hill("#438279", 338, 1.7, 30) +
      hill("#7daa51", 555, -1.7, 22) +
      hill("#c4cb5a", 470, 1.55, 6) +
      repeat(38, () => {
        let x = rand() * 720,
          y = 445 + rand() * 120,
          h = 42 + rand() * 111;
        return path("#154e4c", `M${x} ${y}l22 -${h} 24 ${h}Z`);
      }) +
      hill("#508245", 566, -0.14, 20) +
      flowers,
  ];
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 720 810" preserveAspectRatio="xMidYMid slice" role="img" aria-label="${titles[n]} 风景插画"><defs>${gradient("sky", sky, horizon)}${gradient("sea", "#77d4cf", water)}<filter id="grain${id}"><feTurbulence type="fractalNoise" baseFrequency=".73" numOctaves="3" stitchTiles="stitch"/></filter></defs><rect width="720" height="810" fill="url(#sky${id})"/>${circle(n === 1 ? 363 : 228, n === 1 ? 319 : 192, hero ? 71 : 56, sun)}${clouds}${scenes[n]}${birds}${hero ? "" : `<text x="360" y="108" text-anchor="middle" font-family="Georgia,serif" font-size="80" letter-spacing="12" fill="#fffdf0">${titles[n].toUpperCase()}</text>`}<rect width="100%" height="100%" opacity=".14" filter="url(#grain${id})" style="mix-blend-mode:overlay"/></svg>`;
}

// Local, reproducible artwork. An exported SVG contains no external resources.
function cover(tone, title, details = ["系列编号", "英文副标题"], mountainX = 0) {
  const extra = details
    .filter((x) => !["系列编号", "英文副标题"].includes(x))
    .join("  ·  ");
  const fitted =
    Array.from(extra).length > 35
      ? 'textLength="1240" lengthAdjust="spacingAndGlyphs"'
      : "";
  const [sky, fade, back, mountain, snow, sea, deep, dark, train, petal, sun] =
    {
      blue: [
        "#2278cd",
        "#93dbf2",
        "#4088bc",
        "#4177aa",
        "#f8fbef",
        "#31b9d3",
        "#0081a2",
        "#123e49",
        "#ec4939",
        "#ffcf50",
        "#ffdc89",
      ],
      warm: [
        "#db604d",
        "#ffce8c",
        "#c67157",
        "#9c5557",
        "#ffeac7",
        "#fdaa73",
        "#aa6174",
        "#422e46",
        "#e33e27",
        "#ffe084",
        "#fff0b6",
      ],
      green: [
        "#007f94",
        "#9adfd3",
        "#4b9496",
        "#327884",
        "#edffe9",
        "#57c8bc",
        "#107485",
        "#0d3943",
        "#e15b2b",
        "#fff8aa",
        "#ffffbf",
      ],
    }[tone];
  let seed = 17;
  const rand = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
  const hill = (y, noise, color) =>
    `<path fill="${color}" d="M-5 485 ${repeat(165, (i) => "L" + (i * 9 - 3) + " " + (y + Math.sin(i / 8) * 8 - rand() * noise).toFixed(1))}V490Z"/>`;
  const clouds = repeat(
    5,
    (i) =>
      `<g fill="#fffcec" opacity=".92" transform="translate(${[638, 1180, 395, 1292, -127][i]} ${[102, 148, 198, 69, 220][i]}) scale(${[0.61, 1.25, 0.8, 0.52, 1.05][i]})">${repeat(14, (j) => `<ellipse cx="${j * 16}" cy="${(-rand() * 6).toFixed()}" rx="33" ry="${(22 * Math.sin(j * 0.25) * rand() + 4).toFixed()}"/>`)}<path d="M-80 0H280L66 8Z"/></g>`,
  );
  const car = `<g><rect x="8" y="-6" width="247" height="14" fill="#2b4357" rx="6"/><rect width="262" height="76" rx="9" fill="#ffefc6"/><path fill="${train}" d="M0 8H262V52H0ZM0 58H262V72H0Z"/>${repeat(9, (j) => `<rect x="${j * 27 + 11}" y="15" width="22" height="31" rx="2" fill="#20354a"/><rect x="${j * 27 + 11}" y="16" width="22" height="10" rx="2" fill="#5a9cab"/>`)}<path d="M43 8v66m178-66v66" stroke="#853931" stroke-width="2"/></g>`;
  return `<svg xmlns="http://www.w3.org/2000/svg" width="1440" height="480" viewBox="0 0 1440 480">
 <defs><linearGradient id="sky" x2="0" y2="1"><stop stop-color="${sky}"/><stop offset=".6" stop-color="${fade}"/></linearGradient><linearGradient id="water" x2="0" y2="1"><stop stop-color="${sea}"/><stop offset="1" stop-color="${deep}"/></linearGradient><linearGradient id="haze"><stop stop-color="#063961" stop-opacity=".27"/><stop offset=".46" stop-color="#063961" stop-opacity="0"/></linearGradient>
 <filter id="paper"><feTurbulence type="fractalNoise" baseFrequency=".53" numOctaves="3" stitchTiles="stitch"/></filter></defs>
 <rect width="1440" height="480" fill="url(#sky)"/>
 <circle cx="834" cy="135" r="75" fill="${sun}"/>${clouds}
 <g transform="translate(${Number(mountainX)} 0)">
 <path fill="${mountain}" d="M500 298Q824 236 990 76L1051 79Q1211 236 1488 260V310H460Z"/>
 <path fill="${back}" d="M653 255 946 134 792 240 994 109 911 215 1036 113 1143 218 1093 144 1340 255Z"/>
 <path fill="${snow}" d="M817 200Q913 153 990 76L1051 79Q1091 127 1192 197L1102 155 1093 167 1042 106 1054 156 1017 122 952 184 971 136 900 182 919 153Z"/>
 </g>
 ${hill(256, 18, back)}
 <rect y="258" width="1440" height="222" fill="url(#water)"/>
 ${repeat(94, () => `<path d="M${Math.floor(rand() * 1440)} ${Math.floor(260 + rand() * 82)}h${Math.floor(rand() * 65 + 3)}" stroke="#fffde9" opacity=".65" stroke-width="2"/>`)}
 <path fill="#fffbe4" d="M743 239V296H716ZM748 250V296H765Z M1293 249V283H1277Z"/><path d="M708 299H771L762 304H717Z" fill="#3a4663"/>
 <path fill="${dark}" d="M0 299 42 284 185 321 405 316 639 391H0Z"/>
 <g stroke="${dark}" fill="none"><path stroke-width="7" d="M579 176V435M1261 160V435"/><path stroke-width="5" d="M551 187H617M545 204H626M1225 176H1295M1226 196H1309"/><path stroke-width="2" d="M-30 222Q211 304 579 187Q915 268 1261 176L1450 190M-30 235Q200 307 579 204Q915 274 1261 196L1440 204"/></g>
 <g transform="translate(68 372) rotate(-2)">${repeat(6, (i) => `<g transform="translate(${i * 266} 0)">${car}</g>`)}<path fill="${dark}" d="M-100 74H1500V100H-100Z"/></g>
 ${hill(452, 32, dark)}
 ${repeat(125, () => {
   const x = Math.floor(rand() * 1440),
     y = Math.floor(406 + rand() * 84);
   return `<g transform="translate(${x} ${y})"><path stroke="#659546" stroke-width="3" d="M0 0l10 80"/><circle r="${Math.floor(2 + rand() * 7)}" fill="${rand() > 0.26 ? petal : "#fff5d1"}"/><circle r="2" fill="#de8532"/></g>`;
 })}
 ${repeat(6, (i) => `<path transform="translate(${Math.floor(495 + rand() * 200)} ${Math.floor(27 + rand() * 60)}) scale(${(0.4 + 0.65 * rand()).toFixed(2)})" d="M0 0q12 0 16 4 6-7 16-8Q22-1 16 9Q10 3 0 0" fill="${dark}"/>`)}
 <rect width="1440" height="480" fill="url(#haze)"/>
 <g fill="#fffbed"><text x="82" y="74" font-family="Arial, sans-serif" font-size="21" letter-spacing="7" font-weight="600">${details.includes("系列编号") ? "SUMMER  /  01" : ""}</text>
 <text x="75" y="184" font-family="Noto Serif CJK SC,Songti SC,serif" font-weight="900" font-size="${Math.min(94, Math.floor(436 / Array.from(title).length))}" letter-spacing="5">${esc(title)}</text>
 <text x="82" y="229" font-family="Georgia,serif" font-style="italic" font-size="29" letter-spacing="2">${details.includes("英文副标题") ? "A journey by rail" : ""}</text>
 ${extra ? `<rect x="0" y="409" width="1440" height="71" fill="#102439" opacity=".78"/><text x="720" y="456" text-anchor="middle" font-family="sans-serif" font-size="32" letter-spacing="2" ${fitted}>${esc(extra)}</text>` : ""}</g>
 <rect width="1440" height="480" filter="url(#paper)" opacity=".17" style="mix-blend-mode:overlay"/></svg>`;
}
const coverCache = new Map();
function coverURL(v) {
  const key = JSON.stringify([v.tone, v.heading, v.details, v.mountainX]);
  if (!coverCache.has(key))
    coverCache.set(
      key,
      URL.createObjectURL(
        new Blob([cover(v.tone, v.heading, v.details, v.mountainX)], {
          type: "image/svg+xml;charset=utf-8",
        }),
      ),
    );
  return coverCache.get(key);
}

// The static demo advances one bounded local step per run. All views use the same task.
