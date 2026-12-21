(function () {
  "use strict";

  // ------------------------------------------------------------------
  // Constants
  // ------------------------------------------------------------------

  var RESULTS = ["approved", "conditional", "unsatisfactory", "closure"];
  var TYPES = ["routine", "complaint", "other"];
  var RESULT_LABEL = {
    approved: "Approved",
    conditional: "Conditional",
    unsatisfactory: "Unsatisfactory",
    closure: "Closed",
  };
  var SEVERITY = { approved: 0, conditional: 1, unsatisfactory: 2, closure: 3 };
  var PAGE_SIZE = 150;
  // Default period: old results describe a kitchen that may have changed
  // completely, so the list and map start with recent inspections only.
  // "All time" is one click away in the toolbar.
  var DEFAULT_DAYS = 180;
  var PERIOD_LABEL = { 30: "the last 30 days", 90: "the last 90 days", 180: "the last 6 months", 365: "the last year" };
  var ABQ_CENTER = [35.0844, -106.6504];

  // ------------------------------------------------------------------
  // State (mirrored into the URL hash, so every view is linkable)
  // ------------------------------------------------------------------

  function defaultState() {
    return {
      q: "",
      results: new Set(RESULTS),
      types: new Set(TYPES),
      days: DEFAULT_DAYS, // null = all time
      weeks: null, // null = every report
      category: "",
      sort: "recent",
      place: null,
    };
  }

  var state = defaultState();
  var meta = null; // latest.json
  var places = []; // index.json places
  var placeById = {};
  var markerById = {};
  var refDate = null; // newest report's week_end, the "today" for date filters
  var userLoc = null;
  var userMarker = null;
  var shownLimit = PAGE_SIZE;
  var detailCache = {};
  var selectedMarker = null;
  var lastListScroll = 0;

  var $ = function (id) { return document.getElementById(id); };

  // ------------------------------------------------------------------
  // Helpers
  // ------------------------------------------------------------------

  function esc(s) {
    if (s == null) return "";
    return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }

  function parseDate(iso) { return new Date(iso + "T00:00:00Z"); }

  var dateFmt = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" });
  var shortFmt = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", timeZone: "UTC" });
  function fmtDate(iso) { return iso ? dateFmt.format(parseDate(iso)) : ""; }
  function fmtShort(iso) { return iso ? shortFmt.format(parseDate(iso)) : ""; }
  function fmtRange(a, b) { return fmtShort(a) + " – " + fmtDate(b); }

  function daysBetween(a, b) { return Math.round((a - b) / 86400000); }

  // ------------------------------------------------------------------
  // Result shapes. Every result has its own shape as well as its own color
  // (the orange and red are hard to tell apart for many people), and the
  // same shapes appear on the map, in the legend, and in the list badges.
  //   approved = circle, conditional = diamond,
  //   unsatisfactory = triangle, closed = square with a cross
  // ------------------------------------------------------------------

  var PIN_COLOR = { approved: "#1e8e3e", conditional: "#f2b01e", unsatisfactory: "#f07c3c", closure: "#d93025" };

  // Draws the outline of `result`'s shape centred on (x, y) with "radius" r
  // into anything with the canvas path API.
  function traceShape(ctx, result, x, y, r) {
    if (result === "conditional") {
      var d = r * 1.25;
      ctx.moveTo(x, y - d); ctx.lineTo(x + d, y); ctx.lineTo(x, y + d); ctx.lineTo(x - d, y); ctx.closePath();
    } else if (result === "unsatisfactory") {
      var t = r * 1.35;
      ctx.moveTo(x, y - t); ctx.lineTo(x + t * 0.95, y + t * 0.62); ctx.lineTo(x - t * 0.95, y + t * 0.62); ctx.closePath();
    } else if (result === "closure") {
      var q = r * 0.95;
      ctx.rect(x - q, y - q, 2 * q, 2 * q);
    } else {
      ctx.arc(x, y, r, 0, Math.PI * 2);
    }
  }

  // The same shapes as inline SVG, for badges, the legend and filters.
  function shapeSvg(result, size) {
    size = size || 12;
    var c = size / 2, r = size * 0.36, path;
    if (result === "conditional") {
      var d = r * 1.25;
      path = '<path d="M' + c + " " + (c - d) + "L" + (c + d) + " " + c + "L" + c + " " + (c + d) + "L" + (c - d) + " " + c + 'Z"/>';
    } else if (result === "unsatisfactory") {
      var t = r * 1.35;
      path = '<path d="M' + c + " " + (c - t) + "L" + (c + t * 0.95) + " " + (c + t * 0.62) + "L" + (c - t * 0.95) + " " + (c + t * 0.62) + 'Z"/>';
    } else if (result === "closure") {
      var q = r * 0.95;
      path = '<rect x="' + (c - q) + '" y="' + (c - q) + '" width="' + 2 * q + '" height="' + 2 * q + '"/>' +
        '<path d="M' + (c - q * 0.5) + " " + (c - q * 0.5) + "L" + (c + q * 0.5) + " " + (c + q * 0.5) + "M" + (c + q * 0.5) + " " + (c - q * 0.5) + "L" + (c - q * 0.5) + " " + (c + q * 0.5) +
        '" stroke="#fff" stroke-width="' + Math.max(1.2, size / 9) + '" stroke-linecap="round"/>';
    } else {
      path = '<circle cx="' + c + '" cy="' + c + '" r="' + r + '"/>';
    }
    return '<svg class="shape-icon" viewBox="0 0 ' + size + " " + size + '" width="' + size + '" height="' + size + '" aria-hidden="true" focusable="false" fill="' + PIN_COLOR[result] + '">' + path + "</svg>";
  }

  function badge(result, text) {
    return '<span class="badge ' + esc(result) + '">' + shapeSvg(result, 11) + esc(text || RESULT_LABEL[result] || result) + "</span>";
  }

  function plural(n, word, pl) { return n + " " + (n === 1 ? word : (pl || word + "s")); }

  function distanceKm(lat1, lon1, lat2, lon2) {
    var R = 6371, toRad = Math.PI / 180;
    var dLat = (lat2 - lat1) * toRad, dLon = (lon2 - lon1) * toRad;
    var a = Math.sin(dLat / 2) * Math.sin(dLat / 2) +
      Math.cos(lat1 * toRad) * Math.cos(lat2 * toRad) * Math.sin(dLon / 2) * Math.sin(dLon / 2);
    return 2 * R * Math.asin(Math.sqrt(a));
  }

  function fmtDistance(km) {
    var mi = km * 0.621371;
    return mi < 0.1 ? Math.round(mi * 5280) + " ft" : mi.toFixed(mi < 10 ? 1 : 0) + " mi";
  }

  function isMobile() { return window.matchMedia("(max-width: 760px)").matches; }

  // ------------------------------------------------------------------
  // URL hash <-> state
  // ------------------------------------------------------------------

  function setFromList(value, allowed) {
    var s = new Set(value.split(",").filter(function (v) { return allowed.indexOf(v) !== -1; }));
    return s;
  }

  function readHash() {
    var p = new URLSearchParams(location.hash.replace(/^#/, ""));
    var s = defaultState();
    if (p.get("q")) s.q = p.get("q");
    if (p.has("r")) s.results = setFromList(p.get("r"), RESULTS);
    if (p.has("t")) s.types = setFromList(p.get("t"), TYPES);
    if (p.get("d") === "all") s.days = null;
    else if (p.get("d") && /^\d+$/.test(p.get("d"))) s.days = parseInt(p.get("d"), 10);
    if (p.has("w")) s.weeks = new Set(p.get("w").split(",").filter(Boolean));
    if (p.get("c")) s.category = p.get("c");
    if (p.get("sort") && ["recent", "severity", "name", "near"].indexOf(p.get("sort")) !== -1) s.sort = p.get("sort");
    if (s.sort === "near" && !userLoc) s.sort = "recent";
    if (p.get("place")) s.place = p.get("place");
    return s;
  }

  function hashFor(s) {
    var p = new URLSearchParams();
    if (s.q) p.set("q", s.q);
    if (s.results.size !== RESULTS.length) p.set("r", Array.from(s.results).join(","));
    if (s.types.size !== TYPES.length) p.set("t", Array.from(s.types).join(","));
    if (s.days !== DEFAULT_DAYS) p.set("d", s.days ? String(s.days) : "all");
    if (s.weeks) p.set("w", Array.from(s.weeks).join(","));
    if (s.category) p.set("c", s.category);
    if (s.sort !== "recent") p.set("sort", s.sort);
    if (s.place) p.set("place", s.place);
    var str = p.toString();
    return str ? "#" + str : "";
  }

  function writeHash(push) {
    var h = hashFor(state);
    if (h === location.hash || (h === "" && !location.hash)) return;
    var url = location.pathname + location.search + h;
    // fromList marks entries the app pushed, so the detail view's Back
    // button can use browser history instead of stacking new entries.
    if (push) history.pushState({ fromList: true }, "", url);
    else history.replaceState(null, "", url);
  }

  // ------------------------------------------------------------------
  // Map
  // ------------------------------------------------------------------

  var map = L.map("map", { zoomControl: true, attributionControl: true }).setView(ABQ_CENTER, 12);
  // Standard OpenStreetMap tiles (no API key). In dark mode, style.css
  // inverts the tile pane rather than loading a second tile set.
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19,
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
  }).addTo(map);

  window.abqMap = map; // handy in the console and for browser tests

  // Every restaurant is one fixed dot at its real location (no clustering:
  // cluster circles sit at the average of their members, often in empty
  // space, and regroup on every zoom, which reads as markers jumping).
  // Drawn on a canvas, which handles ~500 dots smoothly.
  var renderer = L.canvas({ padding: 0.5, tolerance: 4 });
  var markerLayer = L.layerGroup().addTo(map);
  // Size follows severity, so closures stand out first; shape and color
  // say which result it is.
  var BASE_RADIUS = { approved: 4.5, conditional: 5, unsatisfactory: 6, closure: 6.5 };
  // Rings are left off at overview zooms, where they merge into a tangle.
  var RING_MIN_ZOOM = 12;

  function radiusFor(result) {
    var z = map.getZoom();
    var bump = z <= 11 ? -1 : z <= 13 ? 0 : z <= 15 ? 1.5 : 3;
    return BASE_RADIUS[result] + bump;
  }

  // A canvas marker drawn as its result's shape. options.ring, when set,
  // is an earlier, worse result in the selected period: drawn as a ring in
  // that result's color around the shape ("approved now, closed earlier").
  var ResultMarker = L.CircleMarker.extend({
    _updatePath: function () {
      var rnd = this._renderer;
      if (!rnd._drawing || this._empty()) return;
      var ctx = rnd._ctx, pt = this._point, r = this._radius, o = this.options;
      if (o.ring && this._map && this._map.getZoom() >= RING_MIN_ZOOM) {
        ctx.beginPath();
        ctx.arc(pt.x, pt.y, r + 4.5, 0, Math.PI * 2);
        ctx.lineWidth = 5; ctx.strokeStyle = "#ffffff"; ctx.stroke();
        ctx.lineWidth = 2.5; ctx.strokeStyle = PIN_COLOR[o.ring]; ctx.stroke();
      }
      ctx.beginPath();
      traceShape(ctx, o.result, pt.x, pt.y, r);
      ctx.fillStyle = PIN_COLOR[o.result];
      ctx.fill();
      ctx.lineWidth = 1.5; ctx.strokeStyle = "#ffffff"; ctx.lineJoin = "round"; ctx.stroke();
      if (o.result === "closure" && r >= 4.5) {
        var q = r * 0.45;
        ctx.beginPath();
        ctx.moveTo(pt.x - q, pt.y - q); ctx.lineTo(pt.x + q, pt.y + q);
        ctx.moveTo(pt.x + q, pt.y - q); ctx.lineTo(pt.x - q, pt.y + q);
        ctx.lineWidth = 1.6; ctx.lineCap = "round"; ctx.stroke(); ctx.lineCap = "butt";
      }
    },
    // Hit area: the ring when there is one, else the shape plus a margin.
    _containsPoint: function (p) {
      var extra = this.options.ring ? 7 : 3;
      return p.distanceTo(this._point) <= this._radius + extra + this._clickTolerance();
    },
  });

  function tooltipFor(p) {
    var t = "<strong>" + esc(p.name) + "</strong><br>" + RESULT_LABEL[p.latest_result] + " " + esc(fmtShort(p.latest_date));
    if (p._ring) t += '<br><span class="tt-earlier">Earlier: ' + RESULT_LABEL[p._ring.result].toLowerCase() + " " + esc(fmtShort(p._ring.date)) + "</span>";
    return t;
  }

  function buildMarkers() {
    // Restaurants sharing an address (food courts, ballpark stands) get a
    // small fixed fan-out (~20m) so each stays clickable when zoomed in.
    var groups = {};
    places.forEach(function (p) {
      if (p.lat == null || p.lon == null) return;
      var key = p.lat.toFixed(5) + "," + p.lon.toFixed(5);
      (groups[key] = groups[key] || []).push(p);
    });
    Object.keys(groups).forEach(function (key) {
      var g = groups[key];
      g.forEach(function (p, i) {
        var lat = p.lat, lon = p.lon;
        if (g.length > 1) {
          var a = (2 * Math.PI * i) / g.length, d = 0.00018;
          lat += d * Math.cos(a);
          lon += (d * Math.sin(a)) / Math.cos((p.lat * Math.PI) / 180);
        }
        var m = new ResultMarker([lat, lon], {
          renderer: renderer,
          radius: radiusFor(p.latest_result),
          result: p.latest_result,
          ring: null,
        });
        m.bindTooltip(function () { return tooltipFor(p); }, { direction: "top", offset: [0, -8] });
        m.on("click", function () { selectPlace(p.id, { from: "map" }); });
        markerById[p.id] = m;
      });
    });
  }

  map.on("zoomend", function () {
    Object.keys(markerById).forEach(function (id) {
      var m = markerById[id];
      m.setRadius(radiusFor(m.options.result));
    });
    if (selectedRing && selectedMarker) selectedRing.setRadius(selectedMarker.getRadius() + 9);
    syncLegend();
  });

  var legend = L.control({ position: "bottomleft" });
  legend.onAdd = function () {
    var div = L.DomUtil.create("div", "legend");
    div.innerHTML = '<div class="legend-row">' + RESULTS.map(function (r) {
      return "<span>" + shapeSvg(r, 14) + RESULT_LABEL[r] + "</span>";
    }).join("") + "</div>" +
      '<div class="legend-row legend-note"><span><svg class="shape-icon" viewBox="0 0 18 18" width="18" height="18" aria-hidden="true">' +
      '<circle cx="9" cy="9" r="7" fill="none" stroke="' + PIN_COLOR.closure + '" stroke-width="2"/><circle cx="9" cy="9" r="3.6" fill="' + PIN_COLOR.approved + '"/></svg>' +
      "Ring: failed or closed earlier in the period</span></div>";
    div.setAttribute("aria-hidden", "true");
    return div;
  };
  legend.addTo(map);
  function syncLegend() {
    var note = legend.getContainer().querySelector(".legend-note");
    if (note) note.hidden = map.getZoom() < RING_MIN_ZOOM;
  }
  syncLegend();

  var selectedRing = null;
  function highlightMarker(id, opts) {
    opts = opts || {};
    if (selectedRing) { map.removeLayer(selectedRing); selectedRing = null; }
    selectedMarker = id ? markerById[id] || null : null;
    if (!selectedMarker) return;
    selectedRing = L.circleMarker(selectedMarker.getLatLng(), {
      renderer: renderer,
      radius: selectedMarker.getRadius() + 9,
      color: "#1a73e8",
      weight: 3,
      fill: false,
      interactive: false,
    }).addTo(map);
    selectedMarker.bringToFront();
    if (opts.pan !== false) map.setView(selectedMarker.getLatLng(), Math.max(map.getZoom(), 15));
  }

  // ------------------------------------------------------------------
  // Filtering & sorting
  // ------------------------------------------------------------------

  function inPeriod(h) {
    return !state.days || !refDate || daysBetween(refDate, parseDate(h.date)) <= state.days;
  }

  function inspectionMatches(h) {
    if (!inPeriod(h)) return false;
    if (!state.results.has(h.result)) return false;
    if (!state.types.has(h.type)) return false;
    if (state.weeks && !state.weeks.has(h.week)) return false;
    if (state.category && h.categories.indexOf(state.category) === -1) return false;
    return true;
  }

  function textMatches(p, words) {
    if (!words.length) return true;
    var hay = p._search;
    return words.every(function (w) { return hay.indexOf(w) !== -1; });
  }

  function worstRecent(p) {
    return p.history.reduce(function (acc, h) { return inPeriod(h) ? Math.max(acc, SEVERITY[h.result]) : acc; }, 0);
  }

  // The worst failed inspection or closure in the period that is worse than
  // the latest result (and older than it), or null. Drives the map ring and
  // the list note. An earlier "conditional" isn't flagged: it is too mild
  // to be worth the visual noise.
  function earlierWorse(p) {
    var cur = SEVERITY[p.latest_result], best = null;
    for (var i = 1; i < p.history.length; i++) {
      var h = p.history[i];
      if (!inPeriod(h) || h.date === p.latest_date) continue;
      if (SEVERITY[h.result] >= SEVERITY.unsatisfactory && SEVERITY[h.result] > cur && (!best || SEVERITY[h.result] > SEVERITY[best.result])) best = h;
    }
    return best;
  }

  // Inspection dates rather than rows: a place with two permits (kitchen
  // and bar) gets two inspections on the same day, which is one visit.
  function visitCount(p) {
    var seen = {};
    p.history.forEach(function (h) { if (inPeriod(h)) seen[h.date] = 1; });
    return Object.keys(seen).length;
  }

  function filtered() {
    var words = state.q.toLowerCase().split(/\s+/).filter(Boolean);
    var out = places.filter(function (p) {
      return textMatches(p, words) && p.history.some(inspectionMatches);
    });
    var byName = function (a, b) { return a.name.localeCompare(b.name); };
    if (state.sort === "name") out.sort(byName);
    else if (state.sort === "severity") {
      out.sort(function (a, b) {
        return (SEVERITY[b.latest_result] - SEVERITY[a.latest_result]) ||
          (worstRecent(b) - worstRecent(a)) || b.latest_date.localeCompare(a.latest_date) || byName(a, b);
      });
    } else if (state.sort === "near" && userLoc) {
      out.forEach(function (p) {
        p._dist = p.lat == null ? Infinity : distanceKm(userLoc[0], userLoc[1], p.lat, p.lon);
      });
      out.sort(function (a, b) { return a._dist - b._dist; });
    } else {
      out.sort(function (a, b) { return b.latest_date.localeCompare(a.latest_date) || byName(a, b); });
    }
    return out;
  }

  function activeFilterCount() {
    var n = 0;
    if (state.results.size !== RESULTS.length) n++;
    if (state.types.size !== TYPES.length) n++;
    if (state.weeks) n++;
    if (state.category) n++;
    return n;
  }

  // ------------------------------------------------------------------
  // Rendering
  // ------------------------------------------------------------------

  function render(opts) {
    opts = opts || {};
    var list = filtered();
    list.forEach(function (p) {
      p._ring = earlierWorse(p);
      var m = markerById[p.id];
      if (m && m.options.ring !== (p._ring && p._ring.result)) {
        m.options.ring = p._ring ? p._ring.result : null;
        if (m._map) m.redraw();
      }
    });

    // Map markers
    // Worst results drawn last, so they sit on top of approved ones.
    var visible = list.filter(function (p) { return markerById[p.id]; }).sort(function (a, b) {
      return (SEVERITY[a.latest_result] - SEVERITY[b.latest_result]) || ((a._ring ? 1 : 0) - (b._ring ? 1 : 0));
    });
    markerLayer.clearLayers();
    visible.forEach(function (p) { markerLayer.addLayer(markerById[p.id]); });
    if (selectedMarker && markerLayer.hasLayer(selectedMarker)) selectedMarker.bringToFront();

    // Count + filter badge
    var unmapped = list.filter(function (p) { return !markerById[p.id]; }).length;
    var countHtml = "Showing " + plural(list.length, "restaurant");
    if (state.days) countHtml += " inspected in " + esc(PERIOD_LABEL[state.days] || "the last " + state.days + " days");
    if (unmapped) countHtml += " (" + unmapped + " not on the map)";
    if (state.days) {
      var older = places.filter(function (p) { return !p.history.some(inPeriod); }).length;
      if (older) countHtml += '. <button type="button" class="linklike" data-action="all-time">Include ' + plural(older, "older restaurant") + "</button>";
    }
    $("count").innerHTML = countHtml;
    var n = activeFilterCount();
    $("filters-badge").hidden = n === 0;
    $("filters-badge").textContent = n;

    // List
    if (!opts.keepLimit) shownLimit = PAGE_SIZE;
    var ul = $("results");
    var html = list.slice(0, shownLimit).map(listItemHtml).join("");
    if (!list.length) {
      html = '<li class="empty">No restaurants match. <button type="button" class="linklike" data-action="reset">Reset filters</button></li>';
    }
    ul.innerHTML = html;
    $("more").hidden = list.length <= shownLimit;
    $("more").textContent = "Show " + Math.min(PAGE_SIZE, list.length - shownLimit) + " more";
  }

  function listItemHtml(p) {
    var last = p.history[0];
    var extra = [];
    if (p._ring) extra.push("Earlier: " + RESULT_LABEL[p._ring.result].toLowerCase() + " " + fmtShort(p._ring.date));
    var visits = visitCount(p);
    if (visits > 1) extra.push(plural(visits, "inspection"));
    if (last.num_violations) extra.push(plural(last.num_violations, "violation") + " last time");
    if (p.lat == null) extra.push("not on map");
    var dist = state.sort === "near" && p._dist != null && isFinite(p._dist) ? '<span class="dist">' + fmtDistance(p._dist) + "</span>" : "";
    return '<li><button type="button" class="result-item" data-id="' + esc(p.id) + '">' +
      '<span class="ri-main"><span class="ri-name">' + esc(p.name) + "</span>" +
      '<span class="ri-addr">' + esc(p.address) + "</span>" +
      (extra.length ? '<span class="ri-extra">' + esc(extra.join(" · ")) + "</span>" : "") + "</span>" +
      '<span class="ri-side">' + badge(p.latest_result) + '<span class="ri-date">' + esc(fmtDate(p.latest_date)) + "</span>" + dist + "</span>" +
      "</button></li>";
  }

  // The latest report's numbers, plus a collapsed list of recent closures
  // and failed inspections (opened with the toggle, so it never pushes the
  // controls and results down unless asked for).
  var alertsOpen = false;
  var recentBad = [];

  function renderSummary() {
    var lw = meta.latest_week;
    var c = lw.by_result;
    var parts = [];
    RESULTS.forEach(function (r) {
      if (c[r]) parts.push(badge(r, c[r] + " " + RESULT_LABEL[r].toLowerCase()));
    });
    recentBad = [];
    places.forEach(function (p) {
      for (var i = 0; i < p.history.length; i++) {
        var h = p.history[i];
        if ((h.result === "closure" || h.result === "unsatisfactory") && daysBetween(refDate, parseDate(h.date)) <= 30) {
          recentBad.push({ p: p, h: h });
          break;
        }
      }
    });
    recentBad.sort(function (a, b) {
      return (SEVERITY[b.h.result] - SEVERITY[a.h.result]) || b.h.date.localeCompare(a.h.date);
    });
    var closures = recentBad.filter(function (x) { return x.h.result === "closure"; }).length;

    var html =
      '<div class="summary-head"><span class="muted">Latest report</span> <strong>' + esc(fmtRange(meta.week_start, meta.week_end)) + "</strong>" +
      (meta.amended_on ? ' <span class="muted small">(amended ' + esc(fmtShort(meta.amended_on)) + ")</span>" : "") + "</div>" +
      '<div class="stats">' + parts.join(" ") + "</div>";
    if (recentBad.length) {
      html += '<button type="button" id="alerts-toggle" class="alerts-toggle" aria-expanded="' + alertsOpen + '" aria-controls="alerts">' +
        '<span class="chev" aria-hidden="true"></span>' +
        "Last 30 days: " + plural(closures, "closure") + ", " + plural(recentBad.length - closures, "failed inspection") +
        "</button>" +
        '<div id="alerts"' + (alertsOpen ? "" : " hidden") + ">" +
        '<ul class="alert-list">' + recentBad.map(function (x) {
          return '<li><button type="button" class="alert-item" data-id="' + esc(x.p.id) + '">' +
            badge(x.h.result) + ' <span class="ai-name">' + esc(x.p.name) + '</span><span class="ai-date">' + esc(fmtShort(x.h.date)) + "</span></button></li>";
        }).join("") + "</ul>" +
        '<button type="button" class="linklike small" data-action="show-recent-bad">Show these on the map</button>' +
        "</div>";
    }
    $("summary").innerHTML = html;
  }

  // ------------------------------------------------------------------
  // Detail view
  // ------------------------------------------------------------------

  function loadDetail(id) {
    if (detailCache[id]) return Promise.resolve(detailCache[id]);
    return fetch("data/places/" + encodeURIComponent(id) + ".json").then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }).then(function (d) { detailCache[id] = d; return d; });
  }

  function selectPlace(id, opts) {
    opts = opts || {};
    if (!placeById[id]) return;
    var changed = state.place !== id;
    state.place = id;
    if (changed) writeHash(true);
    showDetail(id, opts);
  }

  function showDetail(id, opts) {
    opts = opts || {};
    var p = placeById[id];
    if (!p) { closeDetail(); return; }
    if (!$("list-view").hidden) lastListScroll = $("panel").scrollTop;
    $("list-view").hidden = true;
    var dv = $("detail-view");
    dv.hidden = false;
    dv.innerHTML = detailHeaderHtml(p) + '<p class="muted">Loading inspection history…</p>';
    document.title = p.name + " · ABQ Restaurant Inspections";
    if (opts.from === "map" && isMobile()) setMobileView("list");
    $("panel").scrollTop = 0;
    highlightMarker(id);
    loadDetail(id).then(function (d) {
      if (state.place !== id) return;
      dv.innerHTML = detailHeaderHtml(p) + detailBodyHtml(d);
      var h = dv.querySelector("h2");
      if (h && opts.focus !== false) h.focus({ preventScroll: true });
    }).catch(function () {
      dv.innerHTML = detailHeaderHtml(p) + '<p class="error">Couldn’t load this restaurant’s history. Try reloading the page.</p>';
    });
  }

  function detailHeaderHtml(p) {
    var mapsUrl = p.lat != null
      ? "https://www.openstreetmap.org/?mlat=" + p.lat + "&mlon=" + p.lon + "#map=18/" + p.lat + "/" + p.lon
      : "https://www.openstreetmap.org/search?query=" + encodeURIComponent(p.address + ", Albuquerque NM");
    var dirUrl = "https://www.google.com/maps/dir/?api=1&destination=" +
      encodeURIComponent(p.lat != null ? p.lat + "," + p.lon : p.address + ", Albuquerque NM");
    return '<button type="button" class="btn back" data-action="back"><span aria-hidden="true">←</span> All restaurants</button>' +
      '<h2 class="detail-name" tabindex="-1">' + esc(p.name) + "</h2>" +
      '<p class="detail-addr">' + esc(p.address) + "</p>" +
      '<div class="detail-status">' + badge(p.latest_result) + " <span>most recent result, " + esc(fmtDate(p.latest_date)) + "</span></div>" +
      '<div class="detail-actions">' +
      (p.lat != null ? '<button type="button" class="btn small" data-action="show-on-map">Show on map</button>' : "") +
      '<a class="btn small" href="' + esc(dirUrl) + '" target="_blank" rel="noopener">Directions</a>' +
      '<a class="btn small" href="' + esc(mapsUrl) + '" target="_blank" rel="noopener">OpenStreetMap</a>' +
      '<button type="button" class="btn small" data-action="share">Share</button>' +
      "</div>" +
      (p.lat == null ? '<p class="note">This address couldn’t be placed on the map, so it only appears in the list.</p>' : "");
  }

  function detailBodyHtml(d) {
    var totalV = d.history.reduce(function (n, h) { return n + h.violations.length; }, 0);
    var permits = [];
    d.history.forEach(function (h) { if (h.permit_number && permits.indexOf(h.permit_number) === -1) permits.push(h.permit_number); });
    var html = '<p class="muted">' + plural(d.history.length, "inspection") + " on record, " +
      plural(totalV, "violation") + " noted.</p>";
    if (permits.length > 1) {
      html += '<p class="note">This location holds ' + permits.length + " permits (for example a kitchen and a bar), and the City inspects each one separately, so some dates appear more than once.</p>";
    }
    html += '<ol class="timeline">';
    d.history.forEach(function (h) {
      html += '<li class="insp insp-' + esc(h.result) + '">';
      html += '<div class="insp-head"><time datetime="' + esc(h.date) + '">' + esc(fmtDate(h.date)) + "</time>" + badge(h.result, h.result_label) + "</div>";
      html += '<div class="insp-type">' + esc(h.inspection_type) + (h.venue_name ? " · " + esc(h.venue_name) : "") +
        (permits.length > 1 ? " · permit " + esc(h.permit_number) : "") + "</div>";
      if (h.complaint_substantiated !== null && h.complaint_substantiated !== undefined) {
        html += '<div class="insp-note">Complaint ' + (h.complaint_substantiated ? "substantiated" : "not substantiated") + "</div>";
      }
      if (h.notes) html += '<div class="insp-note">' + esc(h.notes).replace(/\n/g, "<br>") + "</div>";
      if (h.violations.length) {
        html += '<ul class="violations">';
        h.violations.forEach(function (v) {
          html += "<li>";
          html += '<div class="v-head"><strong>' + esc(v.item) + "</strong>" + (v.category ? ' <span class="chip">' + esc(v.category) + "</span>" : "") +
            (v.corrected_on_site ? ' <span class="chip ok">Corrected on site</span>' : "") + "</div>";
          if (v.observed) html += '<p class="v-observed">' + esc(v.observed) + "</p>";
          if (v.code_text) html += '<details><summary>Why it matters &amp; what was required</summary><p>' + esc(v.code_text) + "</p></details>";
          html += "</li>";
        });
        html += "</ul>";
      } else {
        html += '<p class="muted small">No violations listed.</p>';
      }
      html += '<a class="source-link" href="' + esc(h.pdf_url) + '" target="_blank" rel="noopener">Source: report for the week of ' +
        esc(fmtShort(h.report_week_start)) + (h.pdf_page ? ", page " + esc(h.pdf_page) : "") + "</a>";
      html += "</li>";
    });
    html += "</ol>";
    return html;
  }

  function closeDetail(opts) {
    opts = opts || {};
    state.place = null;
    $("detail-view").hidden = true;
    $("detail-view").innerHTML = "";
    $("list-view").hidden = false;
    document.title = "ABQ Restaurant Inspections";
    highlightMarker(null);
    $("panel").scrollTop = lastListScroll;
    if (opts.focusId) {
      var btn = document.querySelector('.result-item[data-id="' + CSS.escape(opts.focusId) + '"]');
      if (btn) btn.focus({ preventScroll: false });
    }
  }

  function share(p) {
    var url = location.href;
    if (navigator.share) {
      navigator.share({ title: p.name + " · ABQ Restaurant Inspections", url: url }).catch(function () {});
    } else if (navigator.clipboard) {
      navigator.clipboard.writeText(url).then(function () { toast("Link copied"); }, function () { toast(url); });
    } else {
      toast(url);
    }
  }

  var toastTimer = null;
  function toast(msg) {
    var el = $("toast");
    if (!el) {
      el = document.createElement("div");
      el.id = "toast";
      el.setAttribute("role", "status");
      document.body.appendChild(el);
    }
    el.textContent = msg;
    el.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { el.classList.remove("show"); }, 2500);
  }

  // ------------------------------------------------------------------
  // Controls <-> state
  // ------------------------------------------------------------------

  function syncControls() {
    $("q").value = state.q;
    document.querySelectorAll('#filters input[name="result"]').forEach(function (cb) { cb.checked = state.results.has(cb.value); });
    document.querySelectorAll('#filters input[name="type"]').forEach(function (cb) { cb.checked = state.types.has(cb.value); });
    $("days").value = state.days ? String(state.days) : "all";
    if (state.days && $("days").value !== String(state.days)) {
      var opt = document.createElement("option");
      opt.value = String(state.days);
      opt.textContent = "Last " + state.days + " days";
      $("days").appendChild(opt);
      $("days").value = String(state.days);
    }
    $("category").value = state.category;
    document.querySelectorAll('#weeks input').forEach(function (cb) { cb.checked = !state.weeks || state.weeks.has(cb.value); });
    updateWeeksSummary();
    $("sort").value = state.sort;
  }

  function updateWeeksSummary() {
    var total = document.querySelectorAll("#weeks input").length;
    var on = state.weeks ? state.weeks.size : total;
    $("weeks-summary").textContent = "(" + on + " of " + total + ")";
  }

  function onFilterChange() {
    state.place = null;
    if (!$("detail-view").hidden) closeDetail();
    writeHash(false);
    render();
    fitToResults();
  }

  // After a filter/search change, bring the matching restaurants into view
  // (unless sorting by distance, where the user's surroundings matter more).
  var needsFit = false;
  function fitToResults() {
    if (state.sort === "near" && userLoc) return;
    var layers = markerLayer.getLayers();
    if (!layers.length) return;
    // On a phone the map is hidden behind the list, so it has no size to
    // fit to; fit when it is next shown instead.
    if (!map.getContainer().offsetWidth || getComputedStyle(map.getContainer()).visibility === "hidden") { needsFit = true; return; }
    needsFit = false;
    map.invalidateSize();
    var b = L.latLngBounds(layers.map(function (m) { return m.getLatLng(); }));
    // Small padding on a phone: at 30px the city doesn't fit at zoom 11 and
    // Leaflet drops a whole level. (Fractional zoom would also fix that, but
    // draws hairline seams between tiles.)
    var pad = isMobile() ? 6 : 30;
    map.fitBounds(b, { padding: [pad, pad], maxZoom: 15 });
  }

  function populateFilters() {
    var cat = $("category");
    meta.categories.forEach(function (c) {
      var o = document.createElement("option");
      o.value = c;
      o.textContent = c;
      cat.appendChild(o);
    });
    $("weeks").innerHTML = meta.reports.map(function (r) {
      return '<label><input type="checkbox" name="week" value="' + esc(r.week_start) + '" checked> ' +
        esc(fmtRange(r.week_start, r.week_end)) + ' <span class="muted">(' + r.num_inspections + ")</span></label>";
    }).join("");
  }

  function wireControls() {
    var qTimer = null;
    $("q").addEventListener("input", function (e) {
      clearTimeout(qTimer);
      qTimer = setTimeout(function () { state.q = e.target.value.trim(); onFilterChange(); }, 120);
    });
    $("q").addEventListener("keydown", function (e) {
      if (e.key === "Enter") {
        var first = document.querySelector(".result-item");
        if (first && isMobile()) setMobileView("list");
        if (first) first.focus();
      }
    });

    $("filters").addEventListener("change", function (e) {
      var t = e.target;
      if (t.name === "result" || t.name === "type") {
        var key = t.name === "result" ? "results" : "types";
        state[key] = new Set(Array.prototype.map.call(
          document.querySelectorAll('#filters input[name="' + t.name + '"]:checked'), function (c) { return c.value; }));
      } else if (t.id === "category") {
        state.category = t.value;
      } else if (t.name === "week") {
        var boxes = document.querySelectorAll('#weeks input');
        var on = Array.prototype.filter.call(boxes, function (c) { return c.checked; }).map(function (c) { return c.value; });
        state.weeks = on.length === boxes.length ? null : new Set(on);
        updateWeeksSummary();
      } else {
        return;
      }
      onFilterChange();
    });

    $("days").addEventListener("change", function (e) {
      state.days = e.target.value === "all" ? null : parseInt(e.target.value, 10);
      onFilterChange();
    });

    $("weeks-all").addEventListener("click", function () { state.weeks = null; syncControls(); onFilterChange(); });
    $("weeks-none").addEventListener("click", function () { state.weeks = new Set(); syncControls(); onFilterChange(); });
    $("reset").addEventListener("click", resetFilters);

    $("filters-btn").addEventListener("click", function () {
      var f = $("filters");
      f.hidden = !f.hidden;
      this.setAttribute("aria-expanded", String(!f.hidden));
    });

    $("sort").addEventListener("change", function (e) {
      if (e.target.value === "near" && !userLoc) { locate(); return; }
      state.sort = e.target.value;
      writeHash(false);
      render();
    });

    $("near-btn").addEventListener("click", locate);

    $("more").addEventListener("click", function () {
      shownLimit += PAGE_SIZE;
      render({ keepLimit: true });
    });

    // Delegated clicks: list items, alerts, detail actions
    document.addEventListener("click", function (e) {
      var tog = e.target.closest("#alerts-toggle");
      if (tog) {
        alertsOpen = !alertsOpen;
        tog.setAttribute("aria-expanded", String(alertsOpen));
        $("alerts").hidden = !alertsOpen;
        return;
      }
      var item = e.target.closest(".result-item, .alert-item");
      if (item) { selectPlace(item.getAttribute("data-id"), { from: "list" }); return; }
      var act = e.target.closest("[data-action]");
      if (!act) return;
      var action = act.getAttribute("data-action");
      if (action === "back") {
        var id = state.place;
        if (history.state && history.state.fromList) history.back();
        else { closeDetail({ focusId: id }); writeHash(false); }
      } else if (action === "reset") {
        resetFilters();
      } else if (action === "all-time") {
        state.days = null;
        syncControls();
        onFilterChange();
      } else if (action === "show-recent-bad") {
        state.results = new Set(["unsatisfactory", "closure"]);
        state.days = 30;
        state.weeks = null;
        state.sort = "severity";
        syncControls();
        onFilterChange();
        $("results").focus();
      } else if (action === "show-on-map") {
        if (isMobile()) setMobileView("map");
        highlightMarker(state.place);
      } else if (action === "share") {
        share(placeById[state.place]);
      }
    });

    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape" && state.place && !e.defaultPrevented) {
        var id = state.place;
        closeDetail({ focusId: id });
        writeHash(false);
      } else if (e.key === "/" && document.activeElement && ["INPUT", "SELECT", "TEXTAREA"].indexOf(document.activeElement.tagName) === -1) {
        e.preventDefault();
        $("q").focus();
      }
    });

    // Mobile list/map switch
    document.querySelectorAll(".mobile-switch button").forEach(function (b) {
      b.addEventListener("click", function () { setMobileView(b.getAttribute("data-view")); });
    });

    window.addEventListener("popstate", applyHash);
    window.addEventListener("hashchange", applyHash);
  }

  function resetFilters() {
    state = defaultState();
    if (userLoc) state.sort = "near";
    syncControls();
    onFilterChange();
  }

  function setMobileView(v) {
    document.body.classList.toggle("view-map", v === "map");
    document.body.classList.toggle("view-list", v !== "map");
    document.querySelectorAll(".mobile-switch button").forEach(function (b) {
      b.setAttribute("aria-pressed", String(b.getAttribute("data-view") === v));
    });
    if (v === "map") setTimeout(function () { map.invalidateSize(); if (needsFit && !state.place) fitToResults(); }, 50);
  }

  function applyHash() {
    var next = readHash();
    var placeChanged = next.place !== state.place;
    state = next;
    syncControls();
    render();
    if (state.place && placeById[state.place]) {
      if (placeChanged || $("detail-view").hidden) showDetail(state.place, { focus: false });
    } else if (!$("detail-view").hidden) {
      closeDetail();
    }
  }

  // ------------------------------------------------------------------
  // Geolocation
  // ------------------------------------------------------------------

  function locate() {
    if (!navigator.geolocation) { toast("Location isn’t available in this browser."); return; }
    var btn = $("near-btn");
    btn.disabled = true;
    btn.classList.add("busy");
    navigator.geolocation.getCurrentPosition(function (pos) {
      btn.disabled = false;
      btn.classList.remove("busy");
      userLoc = [pos.coords.latitude, pos.coords.longitude];
      var nearOpt = document.querySelector('#sort option[value="near"]');
      nearOpt.disabled = false;
      state.sort = "near";
      $("sort").value = "near";
      if (userMarker) map.removeLayer(userMarker);
      userMarker = L.circleMarker(userLoc, { radius: 8, color: "#fff", weight: 3, fillColor: "#1a73e8", fillOpacity: 1 })
        .addTo(map).bindTooltip("You are here");
      var far = distanceKm(userLoc[0], userLoc[1], ABQ_CENTER[0], ABQ_CENTER[1]) > 60;
      if (far) toast("You seem to be outside Albuquerque; sorting by distance anyway.");
      else map.setView(userLoc, 15);
      writeHash(false);
      render();
    }, function (err) {
      btn.disabled = false;
      btn.classList.remove("busy");
      toast(err.code === 1 ? "Location permission was denied." : "Couldn’t get your location.");
      $("sort").value = state.sort;
    }, { enableHighAccuracy: false, timeout: 10000, maximumAge: 300000 });
  }

  // ------------------------------------------------------------------
  // Boot
  // ------------------------------------------------------------------

  wireControls();

  Promise.all([
    fetch("data/index.json").then(function (r) { if (!r.ok) throw new Error("index " + r.status); return r.json(); }),
    fetch("data/latest.json").then(function (r) { if (!r.ok) throw new Error("latest " + r.status); return r.json(); }),
  ]).then(function (res) {
    places = res[0].places;
    meta = res[1];
    refDate = parseDate(meta.week_end);
    places.forEach(function (p) {
      p._search = (p.name + " " + p.address).toLowerCase();
      placeById[p.id] = p;
    });
    populateFilters();
    buildMarkers();
    renderSummary();
    applyHash();
    if (!state.place) fitToResults();
  }).catch(function (err) {
    console.error(err);
    var local = /^(localhost|127\.0\.0\.1)$/.test(location.hostname);
    $("summary").innerHTML = '<p class="error">Couldn’t load the inspection data. Please try reloading.</p>' +
      (local ? '<p class="small">Previewing locally? This page needs the built site: run ' +
        '<code>python -m abq_inspections.build</code>, then <code>python -m abq_inspections.serve</code> ' +
        "and open http://localhost:8000/ (not <code>/site/</code>).</p>" : "");
  });
})();
