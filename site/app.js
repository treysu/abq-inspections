(function () {
  "use strict";

  var RESULT_ORDER = ["approved", "conditional", "unsatisfactory", "closure"];
  var RESULT_COLOR = {
    approved: "#2e7d32",
    conditional: "#f9a825",
    unsatisfactory: "#ef6c00",
    closure: "#c62828",
  };

  var map = L.map("map", { zoomControl: true }).setView([35.0844, -106.6504], 12);
  L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19,
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
  }).addTo(map);

  var markerLayer = L.layerGroup().addTo(map);
  var allEntries = []; // { feature, marker }
  var latestMeta = null;

  var filters = {
    results: new Set(RESULT_ORDER),
    types: new Set(["routine", "complaint", "other"]),
    dateRangeDays: null, // null = all time
    reports: null, // Set of report week_start strings; null = every report
    category: "",
    name: "",
  };

  // --------------------------------------------------------------------
  // Data loading
  // --------------------------------------------------------------------

  Promise.all([
    fetch("data/establishments.geojson").then(function (r) { return r.json(); }),
    fetch("data/latest.json").then(function (r) { return r.json(); }),
  ]).then(function (results) {
    var geojson = results[0];
    latestMeta = results[1];
    renderReportMeta(latestMeta);
    populateReportOptions(latestMeta.reports || []);
    populateCategoryOptions(geojson.features);
    buildMarkers(geojson.features);
    applyFilters();
  }).catch(function (err) {
    document.getElementById("report-meta").textContent = "Failed to load inspection data.";
    console.error(err);
  });

  function renderReportMeta(meta) {
    var el = document.getElementById("report-meta");
    var text = "Week of " + meta.week_start + " to " + meta.week_end;
    if (meta.amended_on) text += " (amended " + meta.amended_on + ")";
    text += " — " + meta.num_establishments_published + " establishments mapped";
    if (meta.unpublished && meta.unpublished.length) {
      text += ", " + meta.unpublished.length + " not yet geocoded";
    }
    el.textContent = text;
  }

  function populateReportOptions(reports) {
    var list = document.getElementById("f-reports");
    reports.forEach(function (r) {
      var label = document.createElement("label");
      var cb = document.createElement("input");
      cb.type = "checkbox";
      cb.className = "f-report";
      cb.value = r.week_start;
      cb.checked = true;
      cb.addEventListener("change", syncReportFilter);
      label.appendChild(cb);
      var text = " " + r.week_start + " to " + r.week_end;
      var count = document.createElement("span");
      count.className = "report-count";
      count.textContent = r.num_inspections;
      label.appendChild(document.createTextNode(text));
      label.appendChild(count);
      if (r.amended_on) label.title = "Amended " + r.amended_on;
      list.appendChild(label);
    });
  }

  function syncReportFilter() {
    var boxes = Array.prototype.slice.call(document.querySelectorAll(".f-report"));
    var checked = boxes.filter(function (c) { return c.checked; });
    filters.reports = checked.length === boxes.length
      ? null
      : new Set(checked.map(function (c) { return c.value; }));
    applyFilters();
  }

  function setAllReports(checked) {
    document.querySelectorAll(".f-report").forEach(function (cb) { cb.checked = checked; });
  }

  function populateCategoryOptions(features) {
    var categories = new Set();
    features.forEach(function (f) {
      (f.properties.violation_categories || []).forEach(function (c) { categories.add(c); });
    });
    var select = document.getElementById("f-category");
    Array.from(categories).sort().forEach(function (c) {
      var opt = document.createElement("option");
      opt.value = c;
      opt.textContent = c;
      select.appendChild(opt);
    });
  }

  // --------------------------------------------------------------------
  // Marker placement (fan out establishments that share an address so they
  // never stack invisibly on top of each other, e.g. Isotopes Park's
  // several concession-stand permits all at the same street address)
  // --------------------------------------------------------------------

  function buildMarkers(features) {
    var groups = {};
    features.forEach(function (f) {
      var key = f.geometry.coordinates[1].toFixed(6) + "," + f.geometry.coordinates[0].toFixed(6);
      (groups[key] = groups[key] || []).push(f);
    });

    Object.keys(groups).forEach(function (key) {
      var group = groups[key];
      var n = group.length;
      group.forEach(function (feature, i) {
        var lat = feature.geometry.coordinates[1];
        var lon = feature.geometry.coordinates[0];
        if (n > 1) {
          var angle = (2 * Math.PI * i) / n;
          var offsetDeg = 0.00035; // ~35m, enough to separate pins at normal zoom
          lat += offsetDeg * Math.cos(angle);
          lon += (offsetDeg * Math.sin(angle)) / Math.cos((lat * Math.PI) / 180);
        }
        var marker = L.circleMarker([lat, lon], markerStyle(feature.properties.latest_result));
        marker.bindPopup(function () { return buildPopupHtml(feature); }, { maxWidth: 320 });
        markerLayer.addLayer(marker);
        allEntries.push({ feature: feature, marker: marker });
      });
    });
  }

  function markerStyle(result) {
    return {
      radius: 8,
      weight: 1.5,
      color: "#333",
      fillColor: RESULT_COLOR[result] || "#999",
      fillOpacity: 0.9,
    };
  }

  // --------------------------------------------------------------------
  // Popup content
  // --------------------------------------------------------------------

  function escapeHtml(s) {
    if (s == null) return "";
    return String(s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function buildPopupHtml(feature) {
    var p = feature.properties;
    var html = '<div class="insp-popup">';
    html += "<h3>" + escapeHtml(p.name) + "</h3>";
    html += '<div class="address">' + escapeHtml(p.address) + "</div>";
    html += resultBadge(p.latest_result, p.latest_result_label) + " as of " + escapeHtml(p.latest_date);

    html += '<div class="history-list">';
    p.history.forEach(function (h, idx) {
      html += '<div class="history-entry">';
      html += '<div class="meta"><span>' + escapeHtml(h.date) + " &mdash; " + escapeHtml(h.inspection_type) + "</span>";
      html += resultBadge(h.result, h.result_label) + "</div>";
      if (h.venue_name) html += '<div class="venue">' + escapeHtml(h.venue_name) + "</div>";
      if (h.complaint_substantiated !== null) {
        html += '<div class="complaint-note">Complaint ' +
          (h.complaint_substantiated ? "substantiated" : "unsubstantiated") + "</div>";
      }
      if (h.notes) {
        html += '<div class="complaint-note">' + escapeHtml(h.notes).replace(/\n/g, "<br>") + "</div>";
      }
      h.violations.forEach(function (v, vidx) {
        var codeId = "code-" + idx + "-" + vidx;
        html += '<div class="violation">';
        html += '<div class="item">' + escapeHtml(v.item) + "</div>";
        if (v.observed) html += '<div class="observed">' + escapeHtml(v.observed) + "</div>";
        if (v.corrected_on_site) html += '<div class="corrected">Corrected on site</div>';
        if (v.code_text) {
          html += '<button class="details-toggle" data-target="' + codeId + '">details</button>';
          html += '<div class="code-text" id="' + codeId + '">' + escapeHtml(v.code_text) + "</div>";
        }
        html += "</div>";
      });
      html += '<div class="pdf-link"><a href="' + escapeHtml(h.pdf_url) + '" target="_blank" rel="noopener">View inspection report (page ' +
        escapeHtml(h.pdf_page) + ")</a></div>";
      html += "</div>"; // history-entry
    });
    html += "</div>"; // history-list
    html += "</div>"; // insp-popup
    return html;
  }

  function resultBadge(result, label) {
    return '<span class="result-badge ' + result + '">' + escapeHtml(label) + "</span>";
  }

  map.on("popupopen", function (e) {
    var el = e.popup.getElement();
    if (!el) return;
    el.querySelectorAll(".details-toggle").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var target = document.getElementById(btn.getAttribute("data-target"));
        if (target) target.classList.toggle("open");
      });
    });
  });

  // --------------------------------------------------------------------
  // Filtering
  // --------------------------------------------------------------------

  function inspectionMatchesFilters(h) {
    if (!filters.results.has(h.result)) return false;
    if (!filters.types.has(h.inspection_type_bucket)) return false;
    if (filters.reports && !filters.reports.has(h.report_week_start)) return false;
    if (filters.category && h.violations.every(function (v) { return v.category !== filters.category; })) {
      return false;
    }
    if (filters.dateRangeDays !== null && latestMeta) {
      var ref = new Date(latestMeta.week_end + "T00:00:00Z");
      var d = new Date(h.date + "T00:00:00Z");
      var diffDays = Math.abs((ref - d) / 86400000);
      if (diffDays > filters.dateRangeDays) return false;
    }
    return true;
  }

  function featureVisible(feature) {
    var p = feature.properties;
    if (filters.name && p.name.toLowerCase().indexOf(filters.name) === -1) return false;
    return p.history.some(inspectionMatchesFilters);
  }

  function applyFilters() {
    var shown = 0;
    allEntries.forEach(function (entry) {
      var visible = featureVisible(entry.feature);
      if (visible) {
        if (!markerLayer.hasLayer(entry.marker)) markerLayer.addLayer(entry.marker);
        shown++;
      } else {
        if (markerLayer.hasLayer(entry.marker)) markerLayer.removeLayer(entry.marker);
      }
    });
    var countEl = document.getElementById("filter-count");
    if (countEl) countEl.textContent = "Showing " + shown + " of " + allEntries.length + " establishments";
  }

  // --------------------------------------------------------------------
  // Filter UI wiring
  // --------------------------------------------------------------------

  document.querySelectorAll(".f-result").forEach(function (cb) {
    cb.addEventListener("change", function () {
      filters.results = new Set(
        Array.prototype.slice.call(document.querySelectorAll(".f-result:checked")).map(function (c) { return c.value; })
      );
      applyFilters();
    });
  });

  document.querySelectorAll(".f-type").forEach(function (cb) {
    cb.addEventListener("change", function () {
      filters.types = new Set(
        Array.prototype.slice.call(document.querySelectorAll(".f-type:checked")).map(function (c) { return c.value; })
      );
      applyFilters();
    });
  });

  document.getElementById("f-daterange").addEventListener("change", function (e) {
    filters.dateRangeDays = e.target.value === "all" ? null : parseInt(e.target.value, 10);
    applyFilters();
  });

  document.getElementById("f-reports-all").addEventListener("click", function () {
    setAllReports(true);
    syncReportFilter();
  });

  document.getElementById("f-reports-none").addEventListener("click", function () {
    setAllReports(false);
    syncReportFilter();
  });

  document.getElementById("f-category").addEventListener("change", function (e) {
    filters.category = e.target.value;
    applyFilters();
  });

  var nameInput = document.getElementById("f-name");
  nameInput.addEventListener("input", function (e) {
    filters.name = e.target.value.trim().toLowerCase();
    applyFilters();
  });

  document.getElementById("f-reset").addEventListener("click", function () {
    document.querySelectorAll(".f-result, .f-type, .f-report").forEach(function (cb) { cb.checked = true; });
    document.getElementById("f-daterange").value = "all";
    document.getElementById("f-category").value = "";
    nameInput.value = "";
    filters = {
      results: new Set(RESULT_ORDER),
      types: new Set(["routine", "complaint", "other"]),
      dateRangeDays: null,
      reports: null,
      category: "",
      name: "",
    };
    applyFilters();
  });

  // Mobile filter drawer toggle
  var filterToggle = document.getElementById("filter-toggle");
  var filtersPanel = document.getElementById("filters");
  filterToggle.addEventListener("click", function () {
    var open = filtersPanel.classList.toggle("open");
    filterToggle.setAttribute("aria-expanded", open ? "true" : "false");
  });
})();
