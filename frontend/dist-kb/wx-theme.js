/* 同心元 · 五行日课主题层（知识库侧）
 * 与首页 / 加工厂同一套推算：月令 5 · 日主 4 · 日支 3 · 相生 · 调候补偏，每日定色。
 * 只覆盖品牌色阶、页面底色与圆角，不改布局；浅色/深色模式各自取一套明度。
 */
(function () {
  var GAN = ["甲", "乙", "丙", "丁", "戊", "己", "庚", "辛", "壬", "癸"];
  var ZHI = ["子", "丑", "寅", "卯", "辰", "巳", "午", "未", "申", "酉", "戌", "亥"];
  var GAN_EL = ["wood", "wood", "fire", "fire", "earth", "earth", "metal", "metal", "water", "water"];
  var ZHI_EL = ["water", "earth", "wood", "wood", "earth", "fire", "fire", "earth", "metal", "metal", "earth", "water"];
  var ORDER = ["wood", "fire", "earth", "metal", "water"];
  var MONTHS = [
    [1, 5, 1, "小寒"], [2, 4, 2, "立春"], [3, 5, 3, "惊蛰"], [4, 5, 4, "清明"],
    [5, 5, 5, "立夏"], [6, 6, 6, "芒种"], [7, 7, 7, "小暑"], [8, 7, 8, "立秋"],
    [9, 7, 9, "白露"], [10, 8, 10, "寒露"], [11, 7, 11, "立冬"], [12, 7, 0, "大雪"]
  ];
  var WX = {
    wood: { name: "木", classic: "木曰曲直", solid: "#2e8b62", deep: "#123f2c", light: "#6fd7a2", radii: [4, 6, 10, 14, 18] },
    fire: { name: "火", classic: "火曰炎上", solid: "#d9503f", deep: "#6b1a12", light: "#ffb08a", radii: [3, 5, 8, 12, 16] },
    earth: { name: "土", classic: "土爰稼穑", solid: "#b8862c", deep: "#4d3710", light: "#e8ca86", radii: [2, 4, 6, 9, 12] },
    metal: { name: "金", classic: "金曰从革", solid: "#71809e", deep: "#2b3446", light: "#c9d6ea", radii: [1, 2, 4, 6, 8] },
    water: { name: "水", classic: "水曰润下", solid: "#2c62a8", deep: "#0d2a52", light: "#8fd0f0", radii: [5, 7, 12, 16, 22] }
  };

  function jiazi(d) {
    var n = Math.floor((Date.UTC(d.getFullYear(), d.getMonth(), d.getDate()) - Date.UTC(1900, 0, 1)) / 86400000);
    return ((10 + n) % 60 + 60) % 60;
  }
  function solarMonth(d) {
    var m = d.getMonth() + 1, day = d.getDate(), f = MONTHS[MONTHS.length - 1];
    for (var i = 0; i < MONTHS.length; i++) {
      var t = MONTHS[i];
      if (m > t[0] || (m === t[0] && day >= t[1])) f = t;
    }
    return { label: f[3], el: ZHI_EL[f[2]] };
  }
  function nextEl(e) { return ORDER[(ORDER.indexOf(e) + 1) % 5]; }
  function prevEl(e) { return ORDER[(ORDER.indexOf(e) + 4) % 5]; }
  function reading(d) {
    var jz = jiazi(d), ge = GAN_EL[jz % 10], be = ZHI_EL[jz % 12], mo = solarMonth(d);
    var s = { wood: 0, fire: 0, earth: 0, metal: 0, water: 0 };
    function bump(e, n) { s[e] += n; }
    bump(mo.el, 5); bump(ge, 4); bump(be, 3); bump(prevEl(mo.el), 2); bump(nextEl(mo.el), 1);
    if (ge === mo.el) bump(mo.el, 2);
    if (mo.el === "water") { bump("fire", 3); bump("earth", 1); }
    else if (mo.el === "fire") { bump("water", 3); bump("metal", 1); }
    else if (mo.el === "wood") { bump("metal", 2); bump("fire", 1); }
    else if (mo.el === "metal") { bump("fire", 2); bump("water", 1); }
    else { bump("wood", 2); bump("water", 1); }
    var rank = ORDER.slice().sort(function (a, b) {
      if (s[b] !== s[a]) return s[b] - s[a];
      function tie(e) { return e === mo.el ? 2 : (e === ge ? 1 : 0); }
      return tie(b) - tie(a);
    });
    return { el: rank[0], ganzhi: GAN[jz % 10] + ZHI[jz % 12], month: mo.label };
  }

  function hex2rgb(h) {
    h = String(h).replace("#", "");
    if (h.length === 3) h = h[0] + h[0] + h[1] + h[1] + h[2] + h[2];
    return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)];
  }
  function mix(a, b, t) {
    var x = hex2rgb(a), y = hex2rgb(b);
    var c = x.map(function (v, i) { return Math.round(v + (y[i] - v) * t); });
    return "#" + c.map(function (v) { return ("0" + v.toString(16)).slice(-2); }).join("");
  }
  function scale(base) {
    return [
      mix(base, "#ffffff", 0.90), mix(base, "#ffffff", 0.76), mix(base, "#ffffff", 0.48),
      base,
      mix(base, "#000000", 0.10), mix(base, "#000000", 0.20), mix(base, "#000000", 0.30),
      mix(base, "#000000", 0.40), mix(base, "#000000", 0.50), mix(base, "#000000", 0.62)
    ];
  }

  var current = null;

  function apply() {
    var r = reading(new Date()), w = WX[r.el], root = document.documentElement;
    var dark = root.getAttribute("theme-mode") === "dark";
    var base = dark ? mix(w.solid, "#ffffff", 0.22) : w.solid;
    var sh = scale(base);
    for (var i = 0; i < sh.length; i++) root.style.setProperty("--td-brand-color-" + (i + 1), sh[i]);
    root.style.setProperty("--td-brand-color", dark ? sh[5] : sh[3]);
    root.style.setProperty("--td-brand-color-hover", dark ? sh[4] : sh[2]);
    root.style.setProperty("--td-brand-color-active", dark ? sh[6] : sh[4]);
    root.style.setProperty("--td-brand-color-focus", "rgba(" + hex2rgb(base).join(",") + ",.22)");
    root.style.setProperty("--td-brand-color-light", dark ? mix(w.solid, "#0b0e12", 0.72) : sh[0]);
    root.style.setProperty("--td-brand-color-disabled", mix(base, dark ? "#0b0e12" : "#ffffff", 0.55));
    root.style.setProperty("--td-text-color-brand", dark ? sh[5] : sh[3]);
    root.style.setProperty("--td-text-color-link", dark ? sh[5] : sh[3]);
    root.style.setProperty("--brand-main", dark ? sh[5] : sh[3]);
    root.style.setProperty("--td-bg-color-page", dark ? mix("#0e1116", w.solid, 0.08) : mix("#f2f4f7", w.solid, 0.06));
    root.style.setProperty("--td-radius-small", w.radii[0] + "px");
    root.style.setProperty("--td-radius-default", w.radii[1] + "px");
    root.style.setProperty("--td-radius-medium", w.radii[2] + "px");
    root.style.setProperty("--td-radius-large", w.radii[3] + "px");
    root.style.setProperty("--td-radius-extraLarge", w.radii[4] + "px");
    root.style.setProperty("--wx-solid", w.solid);
    root.style.setProperty("--wx-deep", w.deep);
    root.style.setProperty("--wx-light", w.light);
    root.setAttribute("data-wuxing", r.el);

    if (document.body) {
      document.body.style.background = dark
        ? "radial-gradient(900px 520px at 82% -12%, rgba(" + hex2rgb(w.solid).join(",") + ",.10), transparent 62%), " + mix("#0b0e12", w.solid, 0.04)
        : "radial-gradient(1000px 560px at 12% -10%, rgba(" + hex2rgb(w.solid).join(",") + ",.07), transparent 62%), " + mix("#f4f6f9", w.solid, 0.04);
    }

    var meta = document.querySelector('meta[name="theme-color"]');
    if (!meta) { meta = document.createElement("meta"); meta.name = "theme-color"; document.head.appendChild(meta); }
    meta.content = dark ? mix(w.deep, "#000000", 0.2) : w.solid;

    if (current !== r.el) {
      current = r.el;
      injectBadge();
    }
  }

  function injectBadge() {
    var headers = document.querySelectorAll(".form-header");
    for (var i = 0; i < headers.length; i++) {
      var h = headers[i];
      if (h.querySelector(".wx-login-badge")) continue;
      var r = reading(new Date()), w = WX[r.el];
      var b = document.createElement("div");
      b.className = "wx-login-badge";
      b.title = r.ganzhi + "日 · " + r.month + "令 · 今日以" + w.name + "为用（" + w.classic + "）";
      b.innerHTML = '<i></i>今日·' + w.name + " 当令 · " + w.classic;
      h.appendChild(b);
    }
  }

  function boot() {
    apply();
    setInterval(apply, 60000);
    new MutationObserver(apply).observe(document.documentElement, { attributes: true, attributeFilter: ["theme-mode"] });
    setInterval(injectBadge, 1200);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})();
