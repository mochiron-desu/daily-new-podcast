(function () {
  "use strict";

  function escapeHtml(str) {
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function renderInline(text) {
    let html = escapeHtml(text);
    // Inline code
    html = html.replace(/`([^`]+)`/g, "<code>$1</code>");
    // Markdown links [label](url)
    html = html.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
    // Bare URLs
    html = html.replace(/(^|[\s(>])(https?:\/\/[^\s<)]+)/g, '$1<a href="$2" target="_blank" rel="noopener noreferrer">$2</a>');
    // Bold **text**
    html = html.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    // Italic *text*
    html = html.replace(/(^|[^*])\*([^*]+)\*(?!\*)/g, "$1<em>$2</em>");
    return html;
  }

  function renderMarkdown(md) {
    const lines = md.replace(/\r\n/g, "\n").split("\n");
    const out = [];
    let inList = false;
    let paraBuf = [];

    function flushPara() {
      if (paraBuf.length > 0) {
        out.push("<p>" + renderInline(paraBuf.join(" ")) + "</p>");
        paraBuf = [];
      }
    }

    function closeList() {
      if (inList) {
        out.push("</ul>");
        inList = false;
      }
    }

    for (let i = 0; i < lines.length; i++) {
      const raw = lines[i];
      const trimmed = raw.trim();

      if (!trimmed) {
        flushPara();
        closeList();
        continue;
      }

      const hMatch = trimmed.match(/^(#{1,3})\s+(.*)$/);
      if (hMatch) {
        flushPara();
        closeList();
        const level = hMatch[1].length;
        out.push(`<h${level}>${renderInline(hMatch[2])}</h${level}>`);
        continue;
      }

      const liMatch = trimmed.match(/^(?:[-*]|\u2022)\s+(.*)$/);
      if (liMatch) {
        flushPara();
        if (!inList) {
          out.push("<ul>");
          inList = true;
        }
        out.push(`<li>${renderInline(liMatch[1])}</li>`);
        continue;
      }

      if (trimmed.startsWith(">")) {
        flushPara();
        closeList();
        out.push(`<blockquote>${renderInline(trimmed.slice(1).trim())}</blockquote>`);
        continue;
      }

      closeList();
      paraBuf.push(trimmed);
    }

    flushPara();
    closeList();
    return out.join("\n");
  }

  function toIsoDate(pubDateStr) {
    if (!pubDateStr) return "";
    const d = new Date(pubDateStr);
    if (Number.isNaN(d.getTime())) return "";
    const yyyy = d.getFullYear();
    const mm = String(d.getMonth() + 1).padStart(2, "0");
    const dd = String(d.getDate()).padStart(2, "0");
    return `${yyyy}-${mm}-${dd}`;
  }

  function formatDisplayDate(dateStr, pubDateStr) {
    if (dateStr && /^\d{4}-\d{2}-\d{2}$/.test(dateStr)) {
      const [y, m, d] = dateStr.split("-").map(Number);
      const dt = new Date(Date.UTC(y, m - 1, d));
      return dt.toLocaleDateString("en-US", {
        year: "numeric",
        month: "short",
        day: "numeric",
        timeZone: "UTC",
      });
    }
    if (pubDateStr) {
      const dt = new Date(pubDateStr);
      if (!Number.isNaN(dt.getTime())) {
        return dt.toLocaleDateString("en-US", { year: "numeric", month: "short", day: "numeric" });
      }
    }
    return dateStr || "";
  }

  async function fetchRssEpisodes(rssUrl) {
    const resp = await fetch(rssUrl);
    if (!resp.ok) throw new Error(`Failed to fetch RSS (${resp.status})`);
    const text = await resp.text();
    const doc = new DOMParser().parseFromString(text, "application/xml");
    const items = Array.from(doc.querySelectorAll("channel > item"));
    return items.map((item) => {
      const getText = (sel) => {
        const el = item.querySelector(sel);
        return el ? el.textContent.trim() : "";
      };
      const enc = item.querySelector("enclosure");
      const durEl = item.getElementsByTagName("itunes:duration")[0];
      const title = getText("title");
      const pubDate = getText("pubDate");
      const titleDateMatch = title.match(/\b(\d{4}-\d{2}-\d{2})\b/);
      const dateStr = titleDateMatch ? titleDateMatch[1] : toIsoDate(pubDate);
      return {
        guid: getText("guid"),
        title,
        description: getText("description"),
        pubDate,
        dateStr,
        audioUrl: enc ? enc.getAttribute("url") || "" : "",
        duration: durEl ? durEl.textContent.trim() : "",
      };
    });
  }

  async function fetchManifest(manifestUrl) {
    try {
      const resp = await fetch(manifestUrl);
      if (!resp.ok) return [];
      const data = await resp.json();
      return Array.isArray(data.episodes) ? data.episodes : [];
    } catch (_) {
      return [];
    }
  }

  function matchDossier(episode, manifestEntries) {
    if (!manifestEntries.length) return null;
    if (episode.guid) {
      const byGuid = manifestEntries.find((e) => e.guid && e.guid === episode.guid);
      if (byGuid) return byGuid;
    }
    const titleLower = (episode.title || "").toLowerCase();
    const bySlug = manifestEntries.find((e) => {
      const slug = (e.file || "").replace(/^dossier_\d{4}-\d{2}-\d{2}_?/, "").replace(/\.md$/, "");
      if (!slug) return false;
      const words = slug.split("-").filter((w) => w.length > 3);
      return words.length >= 2 && words.every((w) => titleLower.includes(w));
    });
    if (bySlug) return bySlug;
    if (episode.dateStr) {
      const byDate = manifestEntries.find((e) => e.date === episode.dateStr);
      if (byDate) return byDate;
    }
    return null;
  }

  async function initLandingPage() {
    const cards = Array.from(document.querySelectorAll("[data-show-card]"));
    await Promise.all(
      cards.map(async (card) => {
        const rssUrl = card.getAttribute("data-rss-url");
        const target = card.querySelector("[data-latest-episode]");
        if (!rssUrl || !target) return;
        try {
          const episodes = await fetchRssEpisodes(rssUrl);
          if (!episodes.length) {
            target.innerHTML = '<div class="empty-state">No episodes published yet.</div>';
            return;
          }
          const latest = episodes[0];
          const dateLabel = formatDisplayDate(latest.dateStr, latest.pubDate);
          target.innerHTML = `
            <div class="latest-label">Latest Episode · ${escapeHtml(dateLabel)}${latest.duration ? " · " + escapeHtml(latest.duration) : ""}</div>
            <div class="latest-title">${escapeHtml(latest.title)}</div>
            ${latest.audioUrl ? `<audio controls preload="none" src="${escapeHtml(latest.audioUrl)}"></audio>` : ""}
          `;
        } catch (err) {
          target.innerHTML = `<div class="empty-state">Could not load feed (${escapeHtml(err.message)}).</div>`;
        }
      })
    );
  }

  async function initShowBlog(config) {
    const listEl = document.getElementById("episode-list");
    const searchEl = document.getElementById("episode-search");
    const contentEl = document.getElementById("article-content");
    const sidebarEl = document.getElementById("episode-sidebar");
    const toggleEl = document.getElementById("sidebar-toggle");
    if (!listEl || !contentEl) return;

    function setSidebarOpen(open) {
      if (!sidebarEl || !toggleEl) return;
      sidebarEl.classList.toggle("is-open", open);
      toggleEl.setAttribute("aria-expanded", open ? "true" : "false");
    }

    if (toggleEl && sidebarEl) {
      toggleEl.addEventListener("click", () => {
        setSidebarOpen(!sidebarEl.classList.contains("is-open"));
      });
    }

    let rssEpisodes = [];
    let manifestEntries = [];
    try {
      [rssEpisodes, manifestEntries] = await Promise.all([
        fetchRssEpisodes(config.rssUrl),
        fetchManifest(config.manifestUrl),
      ]);
    } catch (err) {
      contentEl.innerHTML = `<div class="empty-state">Failed to load podcast data: ${escapeHtml(err.message)}</div>`;
      return;
    }

    // Merge RSS episodes and any dossier-only entries (e.g. archived/extra dossiers)
    const merged = rssEpisodes.map((ep) => ({
      ...ep,
      dossier: matchDossier(ep, manifestEntries),
    }));

    const matchedDates = new Set(merged.filter((m) => m.dossier).map((m) => m.dossier.date + "|" + (m.dossier.file || "")));
    for (const entry of manifestEntries) {
      const key = entry.date + "|" + (entry.file || "");
      if (!matchedDates.has(key)) {
        merged.push({
          guid: entry.guid || entry.file || entry.date,
          title: entry.title || `Dossier — ${entry.date}`,
          description: entry.subtitle || "",
          pubDate: entry.date,
          dateStr: entry.date,
          audioUrl: "",
          duration: "",
          dossier: entry,
        });
      }
    }

    merged.sort((a, b) => (b.dateStr || "").localeCompare(a.dateStr || ""));

    // Build date -> episode indices lookup for the desktop calendar
    const dateMap = new Map();
    merged.forEach((ep, idx) => {
      if (ep.dateStr && /^\d{4}-\d{2}-\d{2}$/.test(ep.dateStr)) {
        if (!dateMap.has(ep.dateStr)) dateMap.set(ep.dateStr, []);
        dateMap.get(ep.dateStr).push(idx);
      }
    });

    const validDates = Array.from(dateMap.keys()).sort();
    const minYm = validDates.length ? validDates[0].slice(0, 7) : "";
    const maxYm = validDates.length ? validDates[validDates.length - 1].slice(0, 7) : "";

    let calendarEl = document.getElementById("episode-calendar");
    const drawerEl = document.getElementById("sidebar-drawer");
    if (!calendarEl && drawerEl && validDates.length) {
      calendarEl = document.createElement("div");
      calendarEl.id = "episode-calendar";
      calendarEl.className = "calendar-widget";
      calendarEl.setAttribute("aria-label", "Episode calendar");
      drawerEl.insertBefore(calendarEl, drawerEl.firstChild);
    }

    let viewYear = 0;
    let viewMonth = 0;
    if (maxYm) {
      const [y, m] = maxYm.split("-").map(Number);
      viewYear = y;
      viewMonth = m - 1;
    }

    function renderCalendar() {
      if (!calendarEl || !viewYear) return;
      const ym = `${viewYear}-${String(viewMonth + 1).padStart(2, "0")}`;
      const monthLabel = new Date(Date.UTC(viewYear, viewMonth, 1)).toLocaleDateString("en-US", {
        month: "long",
        year: "numeric",
        timeZone: "UTC",
      });
      const firstDow = new Date(Date.UTC(viewYear, viewMonth, 1)).getUTCDay();
      const daysInMonth = new Date(Date.UTC(viewYear, viewMonth + 1, 0)).getUTCDate();
      const selectedDate = merged[selectedIndex] ? merged[selectedIndex].dateStr : "";
      const canPrev = minYm && ym > minYm;
      const canNext = maxYm && ym < maxYm;

      const weekdays = ["Su", "Mo", "Tu", "We", "Th", "Fr", "Sa"]
        .map((d) => `<span class="cal-weekday" aria-hidden="true">${d}</span>`)
        .join("");

      let cells = "";
      for (let i = 0; i < firstDow; i++) {
        cells += '<span class="cal-day cal-empty" aria-hidden="true"></span>';
      }

      for (let day = 1; day <= daysInMonth; day++) {
        const iso = `${ym}-${String(day).padStart(2, "0")}`;
        const indices = dateMap.get(iso);
        if (indices && indices.length) {
          const isSelected = iso === selectedDate;
          const hasDossier = indices.some((i) => merged[i].dossier);
          const countBadge = indices.length > 1 ? `<span class="cal-count">${indices.length}</span>` : "";
          const cls = [
            "cal-day",
            "cal-has-ep",
            hasDossier ? "cal-has-dossier" : "",
            isSelected ? "is-selected" : "",
          ]
            .filter(Boolean)
            .join(" ");
          const label = `${formatDisplayDate(iso)} (${indices.length} episode${indices.length > 1 ? "s" : ""})`;
          cells += `<button type="button" class="${cls}" data-cal-date="${iso}" aria-label="${escapeHtml(label)}" aria-pressed="${isSelected ? "true" : "false"}">${day}${countBadge}</button>`;
        } else {
          cells += `<span class="cal-day cal-muted">${day}</span>`;
        }
      }

      calendarEl.innerHTML = `
        <div class="cal-header">
          <button type="button" class="cal-nav" data-cal-nav="-1" aria-label="Previous month" ${canPrev ? "" : "disabled"}>&lsaquo;</button>
          <span class="cal-month-label">${escapeHtml(monthLabel)}</span>
          <button type="button" class="cal-nav" data-cal-nav="1" aria-label="Next month" ${canNext ? "" : "disabled"}>&rsaquo;</button>
        </div>
        <div class="cal-grid">
          ${weekdays}
          ${cells}
        </div>
      `;

      calendarEl.querySelectorAll("[data-cal-nav]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const delta = Number(btn.getAttribute("data-cal-nav"));
          const next = new Date(Date.UTC(viewYear, viewMonth + delta, 1));
          viewYear = next.getUTCFullYear();
          viewMonth = next.getUTCMonth();
          renderCalendar();
        });
      });

      calendarEl.querySelectorAll("[data-cal-date]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const iso = btn.getAttribute("data-cal-date");
          const indices = dateMap.get(iso);
          if (!indices || !indices.length) return;
          if (searchEl && searchEl.value) {
            searchEl.value = "";
          }
          selectEpisode(indices[0]);
        });
      });
    }

    let selectedIndex = 0;
    const urlDate = new URLSearchParams(window.location.search).get("date");
    if (urlDate) {
      const found = merged.findIndex((m) => m.dateStr === urlDate);
      if (found >= 0) selectedIndex = found;
    }

    async function selectEpisode(idx) {
      selectedIndex = idx;
      const ep = merged[idx];
      if (!ep) return;

      if (ep.dateStr && /^\d{4}-\d{2}-\d{2}$/.test(ep.dateStr)) {
        const [y, m] = ep.dateStr.split("-").map(Number);
        viewYear = y;
        viewMonth = m - 1;
      }

      renderCalendar();
      renderList(searchEl ? searchEl.value : "");
      const activeBtn = listEl.querySelector(".episode-item.active");
      if (activeBtn) {
        activeBtn.scrollIntoView({ block: "nearest" });
      }

      const dateLabel = formatDisplayDate(ep.dateStr, ep.pubDate);
      const bannerHtml = `
        <div class="episode-banner">
          <div class="episode-banner-meta">${escapeHtml(dateLabel)}${ep.duration ? " · " + escapeHtml(ep.duration) : ""}${ep.dossier && ep.dossier.category ? " · " + escapeHtml(ep.dossier.category) : ""}</div>
          <h2>${escapeHtml(ep.title)}</h2>
          ${ep.audioUrl ? `<audio controls preload="none" src="${escapeHtml(ep.audioUrl)}"></audio>` : ""}
        </div>
      `;

      if (ep.dossier && ep.dossier.file) {
        contentEl.innerHTML = bannerHtml + '<div class="empty-state">Loading dossier...</div>';
        try {
          const resp = await fetch(`${config.dossierBaseUrl}/${ep.dossier.file}`);
          if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
          const md = await resp.text();
          contentEl.innerHTML = bannerHtml + `<div class="dossier-content">${renderMarkdown(md)}</div>`;
        } catch (err) {
          contentEl.innerHTML =
            bannerHtml +
            `<div class="empty-state">Could not load dossier markdown (${escapeHtml(err.message)}).</div>`;
        }
      } else {
        contentEl.innerHTML =
          bannerHtml +
          `<div class="dossier-content"><p>${escapeHtml(ep.description || "No written dossier archived for this episode.")}</p></div>`;
      }

      if (ep.dateStr) {
        const url = new URL(window.location.href);
        url.searchParams.set("date", ep.dateStr);
        window.history.replaceState({}, "", url.toString());
      }
    }

    function renderList(filterText) {
      const q = (filterText || "").trim().toLowerCase();
      listEl.innerHTML = "";
      merged.forEach((ep, idx) => {
        if (q) {
          const hay = `${ep.title} ${ep.dateStr} ${ep.description}`.toLowerCase();
          if (!hay.includes(q)) return;
        }
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "episode-item" + (idx === selectedIndex ? " active" : "");
        const dateLabel = formatDisplayDate(ep.dateStr, ep.pubDate);
        btn.innerHTML = `
          <div class="episode-item-meta">
            <span>${escapeHtml(dateLabel)}</span>
            ${ep.dossier ? '<span class="badge-dossier">Dossier</span>' : ""}
          </div>
          <div class="episode-item-title">${escapeHtml(ep.title)}</div>
        `;
        btn.addEventListener("click", () => {
          selectEpisode(idx);
          if (window.innerWidth <= 880) {
            setSidebarOpen(false);
            contentEl.scrollIntoView({ behavior: "smooth", block: "start" });
          }
        });
        listEl.appendChild(btn);
      });
    }

    if (toggleEl && merged.length > 0) {
      const labelSpan = toggleEl.querySelector("span");
      if (labelSpan) {
        labelSpan.textContent = `Browse Episodes (${merged.length})`;
      }
    }

    if (searchEl) {
      searchEl.addEventListener("input", () => renderList(searchEl.value));
    }

    if (merged.length > 0) {
      await selectEpisode(selectedIndex);
    } else {
      contentEl.innerHTML = '<div class="empty-state">No episodes found yet.</div>';
    }
  }

  window.PodcastBlog = {
    initLandingPage,
    initShowBlog,
  };
})();
