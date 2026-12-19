(function () {
  "use strict";

  var LAYER_LABELS = {
    p: "phrase",
    l: "lexicon",
    s: "stem+suffix",
    a: "affix+root",
    g: "g2p_fallback",
  };

  var ERROR_TYPES = [
    { value: "wrong_etymology", label: "Wrong Etymology" },
    { value: "wrong_vowel", label: "Wrong Vowel" },
    { value: "bad_affix_split", label: "Bad Affix Split" },
    { value: "g2p_bug", label: "G2P Bug" },
    { value: "proper_noun", label: "Proper Noun" },
    { value: "phrase", label: "Phrase" },
    { value: "other", label: "Other" },
  ];

  var BLOCK_SELECTOR =
    "p, li, td, th, dd, dt, h1, h2, h3, h4, h5, h6, blockquote, figcaption, div";

  var state = {
    wikiTitle: "",
    sourcePage: "",
    aiTriggerMode: "manual",
    openNotesCount: 0,
    popoverEl: null,
    selectionChipEl: null,
    toastContainerEl: null,
    pendingSelection: null,
  };

  function getWikiTitle() {
    if (document.body) {
      var bodyTitle = document.body.getAttribute("data-wiki-title");
      if (bodyTitle && bodyTitle.trim()) return bodyTitle.trim();
    }
    var bar = document.getElementById("db-proxy-bar");
    if (bar) {
      var barTitle = bar.getAttribute("data-wiki-title");
      if (barTitle && barTitle.trim()) return barTitle.trim();
    }
    return "";
  }

  function makeEl(tag, className, text) {
    var el = document.createElement(tag);
    if (className) el.className = className;
    if (typeof text === "string") el.textContent = text;
    return el;
  }

  function ensureToastContainer() {
    if (state.toastContainerEl && document.body.contains(state.toastContainerEl)) {
      return state.toastContainerEl;
    }
    var container = makeEl("div", "db-toast-container");
    container.setAttribute("aria-live", "polite");
    container.setAttribute("aria-atomic", "false");
    document.body.appendChild(container);
    state.toastContainerEl = container;
    return container;
  }

  function showToast(message, kind) {
    var container = ensureToastContainer();
    var cls = "db-toast";
    if (kind === "success") cls += " db-toast-success";
    else if (kind === "info") cls += " db-toast-info";
    else if (kind === "error") cls += " db-toast-error";
    var toast = makeEl("div", cls, message);
    toast.setAttribute("role", kind === "error" ? "alert" : "status");
    container.appendChild(toast);
    window.setTimeout(function () {
      if (toast.parentNode) toast.parentNode.removeChild(toast);
    }, 4200);
  }

  function updateNotesBadge(count) {
    state.openNotesCount = Math.max(0, Number(count) || 0);
    var badge = document.getElementById("db-article-notes-badge");
    if (!badge) return;
    badge.textContent = state.openNotesCount + (state.openNotesCount === 1 ? " note" : " notes");
    badge.setAttribute("data-count", String(state.openNotesCount));
    if (badge.tagName === "A") {
      badge.setAttribute(
        "href",
        "/#notes?source=wiki:" + encodeURIComponent(state.wikiTitle)
      );
    }
  }

  function markFlaggedWords(bnWord, targetEls) {
    if (Array.isArray(targetEls)) {
      for (var i = 0; i < targetEls.length; i++) {
        targetEls[i].classList.add("db-flagged");
      }
    }
    if (!bnWord || bnWord.indexOf(" ") !== -1) return;
    var nodes = document.querySelectorAll("w[data-b]");
    for (var j = 0; j < nodes.length; j++) {
      if ((nodes[j].getAttribute("data-b") || "").trim() === bnWord) {
        nodes[j].classList.add("db-flagged");
      }
    }
  }

  function fetchSettings() {
    if (typeof window.fetch !== "function") return;
    window
      .fetch("/api/settings", { headers: { Accept: "application/json" } })
      .then(function (resp) {
        if (!resp.ok) return null;
        return resp.json();
      })
      .then(function (data) {
        if (!data || typeof data !== "object") return;
        var mode =
          data.settings && typeof data.settings.ai_trigger_mode === "string"
            ? data.settings.ai_trigger_mode
            : data.ai_trigger_mode;
        if (mode === "auto" || mode === "manual") {
          state.aiTriggerMode = mode;
        }
      })
      .catch(function () {
        /* Standalone or offline preview: leave AI auto-trigger off. */
      });
  }

  function refreshNotesBadge() {
    if (typeof window.fetch !== "function" || !state.sourcePage) return;
    var url =
      "/api/notes?source_page=" +
      encodeURIComponent(state.sourcePage) +
      "&status=active";
    window
      .fetch(url, { headers: { Accept: "application/json" } })
      .then(function (resp) {
        if (!resp.ok) return null;
        return resp.json();
      })
      .then(function (data) {
        if (!data || typeof data !== "object") return;
        var count =
          typeof data.total === "number"
            ? data.total
            : Array.isArray(data.items)
              ? data.items.length
              : 0;
        updateNotesBadge(count);
        if (Array.isArray(data.items)) {
          for (var i = 0; i < data.items.length; i++) {
            var item = data.items[i];
            if (item && typeof item.bn_word === "string") {
              markFlaggedWords(item.bn_word.trim(), null);
            }
          }
        }
      })
      .catch(function () {
        /* Standalone or unauthenticated view: keep badge gracefully quiet. */
      });
  }

  function extractBengaliFromContainer(container) {
    var parts = [];
    var walker = document.createTreeWalker(
      container,
      NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT,
      null
    );
    var node;
    while ((node = walker.nextNode())) {
      if (node.nodeType === Node.ELEMENT_NODE) {
        if (node.tagName === "W" && node.hasAttribute("data-b")) {
          parts.push(node.getAttribute("data-b") || "");
        }
      } else if (node.nodeType === Node.TEXT_NODE) {
        var parentEl = node.parentElement;
        if (parentEl && parentEl.closest("w[data-b]")) continue;
        parts.push(node.nodeValue || "");
      }
    }
    return parts.join("").replace(/\s+/g, " ").trim();
  }

  function extractContextSentence(wordEl, targetBn) {
    var container = wordEl.closest(BLOCK_SELECTOR) || document.body;
    if (!container) return targetBn || "";
    var text = extractBengaliFromContainer(container);
    if (!text) text = (container.textContent || "").replace(/\s+/g, " ").trim();
    if (text.length <= 260) return text;
    var idx = targetBn ? text.indexOf(targetBn) : -1;
    if (idx === -1) return text.slice(0, 260);
    var start = Math.max(0, idx - 110);
    var end = Math.min(text.length, idx + targetBn.length + 110);
    var slice = text.slice(start, end).trim();
    if (start > 0) slice = "…" + slice;
    if (end < text.length) slice = slice + "…";
    return slice;
  }

  function closePopover() {
    if (state.popoverEl && state.popoverEl.parentNode) {
      state.popoverEl.parentNode.removeChild(state.popoverEl);
    }
    state.popoverEl = null;
  }

  function hideSelectionChip() {
    if (state.selectionChipEl && state.selectionChipEl.parentNode) {
      state.selectionChipEl.parentNode.removeChild(state.selectionChipEl);
    }
    state.selectionChipEl = null;
    state.pendingSelection = null;
  }

  function positionFixedBox(el, anchorRect, widthHint, heightHint) {
    var margin = 12;
    var vw = window.innerWidth || 1024;
    var vh = window.innerHeight || 768;
    var w = el.offsetWidth || widthHint || 340;
    var h = el.offsetHeight || heightHint || 280;

    var left = anchorRect.left + anchorRect.width / 2 - w / 2;
    if (left + w > vw - margin) left = vw - w - margin;
    if (left < margin) left = margin;

    var top = anchorRect.bottom + 8;
    if (top + h > vh - margin) {
      var above = anchorRect.top - h - 8;
      top = above >= margin ? above : Math.max(margin, vh - h - margin);
    }

    el.style.left = Math.round(left) + "px";
    el.style.top = Math.round(top) + "px";
  }

  function triggerAiSuggest(noteId, bnWord) {
    if (!noteId || typeof window.fetch !== "function") return;
    window
      .fetch("/api/notes/" + encodeURIComponent(String(noteId)) + "/suggest", {
        method: "POST",
      })
      .then(function (resp) {
        if (resp.ok) {
          showToast('AI suggestion ready for "' + bnWord + '"', "info");
        }
      })
      .catch(function () {
        /* Non-blocking background call; note is already saved. */
      });
  }

  function openFlagPopover(info) {
    closePopover();
    hideSelectionChip();

    var pop = makeEl("div", "db-flag-popover");
    pop.setAttribute("role", "dialog");
    pop.setAttribute("aria-label", "Flag transliteration error");

    var header = makeEl("div", "db-popover-header");
    header.appendChild(makeEl("h3", "db-popover-title", "Flag Word / Phrase"));
    var closeBtn = makeEl("button", "db-popover-close", "×");
    closeBtn.type = "button";
    closeBtn.setAttribute("aria-label", "Close");
    closeBtn.addEventListener("click", closePopover);
    header.appendChild(closeBtn);
    pop.appendChild(header);

    var preview = makeEl("div", "db-popover-preview");
    var bnCol = makeEl("div", "");
    bnCol.appendChild(makeEl("div", "db-preview-label", "Bengali"));
    bnCol.appendChild(makeEl("div", "db-preview-bn", info.bnWord));
    var paCol = makeEl("div", "");
    paCol.appendChild(makeEl("div", "db-preview-label", "Current Output"));
    paCol.appendChild(makeEl("div", "db-preview-pa", info.paText));
    preview.appendChild(bnCol);
    preview.appendChild(paCol);
    pop.appendChild(preview);

    var meta = makeEl("div", "db-popover-meta");
    meta.appendChild(makeEl("span", "db-meta-pill", info.layerLabel));
    if (info.ipa) {
      meta.appendChild(makeEl("span", "", "IPA: /" + info.ipa + "/"));
    }
    if (state.sourcePage) {
      meta.appendChild(makeEl("span", "", state.sourcePage));
    }
    pop.appendChild(meta);

    var form = document.createElement("form");

    var typeField = makeEl("div", "db-field");
    var typeLabel = makeEl("label", "", "Error Type");
    typeLabel.setAttribute("for", "db-flag-error-type");
    var select = document.createElement("select");
    select.id = "db-flag-error-type";
    select.name = "error_type";
    var defaultErrorType = info.bnWord.indexOf(" ") !== -1 ? "phrase" : "wrong_etymology";
    for (var i = 0; i < ERROR_TYPES.length; i++) {
      var opt = document.createElement("option");
      opt.value = ERROR_TYPES[i].value;
      opt.textContent = ERROR_TYPES[i].label;
      if (opt.value === defaultErrorType) {
        opt.selected = true;
      }
      select.appendChild(opt);
    }
    typeField.appendChild(typeLabel);
    typeField.appendChild(select);
    form.appendChild(typeField);

    var noteField = makeEl("div", "db-field");
    var noteLabel = makeEl("label", "", "Note (optional)");
    noteLabel.setAttribute("for", "db-flag-note-input");
    var textarea = document.createElement("textarea");
    textarea.id = "db-flag-note-input";
    textarea.name = "note";
    textarea.placeholder = "Describe expected spelling, root, or vowel...";
    noteField.appendChild(noteLabel);
    noteField.appendChild(textarea);
    form.appendChild(noteField);

    var errBox = makeEl("div", "db-popover-error");
    errBox.hidden = true;
    form.appendChild(errBox);

    var actions = makeEl("div", "db-popover-actions");
    var cancelBtn = makeEl("button", "db-btn-secondary", "Cancel");
    cancelBtn.type = "button";
    cancelBtn.addEventListener("click", closePopover);
    var submitBtn = makeEl("button", "db-btn-primary", "Submit Flag");
    submitBtn.type = "submit";
    actions.appendChild(cancelBtn);
    actions.appendChild(submitBtn);
    form.appendChild(actions);

    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      errBox.hidden = true;
      submitBtn.disabled = true;
      submitBtn.textContent = "Saving...";

      var payload = {
        bn_word: info.bnWord,
        context_sentence: info.contextSentence,
        source_page: state.sourcePage,
        error_type: select.value,
        note: textarea.value.trim(),
      };

      window
        .fetch("/api/notes", {
          method: "POST",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: JSON.stringify(payload),
        })
        .then(function (resp) {
          return resp
            .json()
            .catch(function () {
              return {};
            })
            .then(function (body) {
              if (!resp.ok) {
                var detail =
                  body && typeof body.detail === "string"
                    ? body.detail
                    : "Request failed (HTTP " + resp.status + ")";
                throw new Error(detail);
              }
              return body;
            });
        })
        .then(function (body) {
          var savedNote = body && body.note ? body.note : body;
          markFlaggedWords(info.bnWord, info.targetEls);
          closePopover();
          refreshNotesBadge();

          var autoTrigger = state.aiTriggerMode === "auto" && savedNote && savedNote.id;
          if (autoTrigger) {
            showToast(
              'Flagged "' + info.bnWord + '" — requesting AI suggestion...',
              "success"
            );
            triggerAiSuggest(savedNote.id, info.bnWord);
          } else {
            showToast('Flagged "' + info.bnWord + '"', "success");
          }
        })
        .catch(function (err) {
          errBox.textContent = err && err.message ? err.message : "Could not save flag.";
          errBox.hidden = false;
          submitBtn.disabled = false;
          submitBtn.textContent = "Submit Flag";
        });
    });

    pop.appendChild(form);
    document.body.appendChild(pop);
    state.popoverEl = pop;
    positionFixedBox(pop, info.anchorRect, 340, 320);
    textarea.focus();
  }

  function getSelectedWords(range) {
    var allWords = document.querySelectorAll("w[data-b]");
    var matched = [];
    for (var i = 0; i < allWords.length; i++) {
      var el = allWords[i];
      if (el.closest(".db-flag-popover, .dobhashi-banner")) continue;
      var intersects = false;
      try {
        intersects = range.intersectsNode(el);
      } catch (_err) {
        intersects = false;
      }
      if (intersects) matched.push(el);
    }
    return matched;
  }

  function showSelectionChip(info) {
    hideSelectionChip();
    var chip = makeEl("button", "db-selection-chip", "Flag selection (" + info.targetEls.length + " words)");
    chip.type = "button";
    // Keep text selection alive on mousedown so selectionchange does not remove the chip before click fires.
    chip.addEventListener("mousedown", function (ev) {
      ev.preventDefault();
    });
    chip.addEventListener("click", function (ev) {
      ev.preventDefault();
      ev.stopPropagation();
      var saved = state.pendingSelection;
      if (saved) openFlagPopover(saved);
    });
    document.body.appendChild(chip);
    state.selectionChipEl = chip;
    state.pendingSelection = info;
    positionFixedBox(chip, info.anchorRect, 190, 34);
  }

  function bindStickyBar() {
    var flagBtn = document.getElementById("db-toggle-flag");
    if (flagBtn) {
      flagBtn.setAttribute(
        "aria-pressed",
        document.body.classList.contains("flag-mode") ? "true" : "false"
      );
      flagBtn.addEventListener("click", function () {
        var on = document.body.classList.toggle("flag-mode");
        flagBtn.classList.toggle("active", on);
        flagBtn.setAttribute("aria-pressed", on ? "true" : "false");
        if (!on) closePopover();
      });
    }

    var glossBtn = document.getElementById("db-toggle-gloss");
    if (glossBtn) {
      glossBtn.setAttribute(
        "aria-pressed",
        document.body.classList.contains("show-gloss") ? "true" : "false"
      );
      glossBtn.addEventListener("click", function () {
        var on = document.body.classList.toggle("show-gloss");
        glossBtn.classList.toggle("active", on);
        glossBtn.setAttribute("aria-pressed", on ? "true" : "false");
      });
    }

    var refreshBtn = document.getElementById("db-refresh-article");
    if (refreshBtn) {
      refreshBtn.addEventListener("click", function (ev) {
        ev.preventDefault();
        try {
          var url = new URL(window.location.href);
          url.searchParams.set("nocache", "1");
          window.location.assign(url.toString());
        } catch (_err) {
          window.location.reload();
        }
      });
    }

    var badge = document.getElementById("db-article-notes-badge");
    if (badge && badge.tagName === "A" && state.wikiTitle) {
      badge.setAttribute(
        "href",
        "/#notes?source=wiki:" + encodeURIComponent(state.wikiTitle)
      );
    }
  }

  function bindInteractions() {
    // Capture-phase click handler so Flag Mode and Alt+Click intercept <w> inside <a> links
    document.addEventListener(
      "click",
      function (ev) {
        var target = ev.target;
        if (!(target instanceof Element)) return;

        if (target.closest(".db-flag-popover, .db-selection-chip")) return;

        if (state.popoverEl && !target.closest(".db-flag-popover")) {
          if (!target.closest("w[data-b]") || !document.body.classList.contains("flag-mode")) {
            closePopover();
          }
        }

        if (target.closest(".dobhashi-banner")) return;

        var wordEl = target.closest("w[data-b]");
        if (!wordEl) return;

        var isFlagMode = document.body.classList.contains("flag-mode");
        if (!isFlagMode && !ev.altKey) return;

        var sel = window.getSelection ? window.getSelection() : null;
        if (sel && !sel.isCollapsed && sel.toString().trim().length > 0) return;

        ev.preventDefault();
        ev.stopPropagation();
        if (typeof ev.stopImmediatePropagation === "function") {
          ev.stopImmediatePropagation();
        }

        var bnWord = (wordEl.getAttribute("data-b") || "").trim();
        if (!bnWord) return;
        var paText = (wordEl.textContent || "").trim();
        var layerCode = wordEl.getAttribute("data-l") || "";
        var ipa = wordEl.getAttribute("data-i") || "";

        openFlagPopover({
          anchorRect: wordEl.getBoundingClientRect(),
          bnWord: bnWord,
          paText: paText,
          layerLabel: LAYER_LABELS[layerCode] || layerCode || "unknown",
          ipa: ipa,
          contextSentence: extractContextSentence(wordEl, bnWord),
          targetEls: [wordEl],
        });
      },
      true
    );

    // Multi-word selection chip
    document.addEventListener("mouseup", function (ev) {
      var target = ev.target;
      if (target instanceof Element && target.closest(".db-flag-popover, .db-selection-chip, .dobhashi-banner")) {
        return;
      }
      window.setTimeout(function () {
        var sel = window.getSelection ? window.getSelection() : null;
        if (!sel || sel.isCollapsed || sel.rangeCount === 0) {
          hideSelectionChip();
          return;
        }
        var range = sel.getRangeAt(0);
        var words = getSelectedWords(range);
        if (words.length < 2) {
          hideSelectionChip();
          return;
        }
        var bnParts = [];
        var paParts = [];
        for (var i = 0; i < words.length; i++) {
          var b = (words[i].getAttribute("data-b") || "").trim();
          var p = (words[i].textContent || "").trim();
          if (b) bnParts.push(b);
          if (p) paParts.push(p);
        }
        if (bnParts.length < 2) {
          hideSelectionChip();
          return;
        }
        var bnPhrase = bnParts.join(" ");
        var paPhrase = paParts.join(" ");
        var rect = range.getBoundingClientRect();
        if (!rect || (rect.width === 0 && rect.height === 0)) {
          rect = words[0].getBoundingClientRect();
        }
        showSelectionChip({
          anchorRect: rect,
          bnWord: bnPhrase,
          paText: paPhrase,
          layerLabel: "phrase (" + words.length + " words)",
          ipa: "",
          contextSentence: extractContextSentence(words[0], bnParts[0]),
          targetEls: words,
        });
      }, 0);
    });

    document.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape") {
        closePopover();
        hideSelectionChip();
      }
    });

    document.addEventListener("selectionchange", function () {
      var sel = window.getSelection ? window.getSelection() : null;
      if (!sel || sel.isCollapsed) {
        hideSelectionChip();
      }
    });
  }

  function init() {
    state.wikiTitle = getWikiTitle();
    state.sourcePage = state.wikiTitle ? "wiki:" + state.wikiTitle : "";
    bindStickyBar();
    bindInteractions();
    fetchSettings();
    refreshNotesBadge();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
