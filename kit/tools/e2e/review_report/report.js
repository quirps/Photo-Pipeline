/* Photo Pipeline standard review report behavior.
 *
 * DOM contract (see template.py / README.md):
 *   .photo-card[data-tag,data-part,data-mode,data-changed,data-flag,data-reasons,
 *               data-diff,data-search,data-orig,data-with,data-without,data-diffimg]
 *     .compare > img.after, img.before, .tag-before, .tag-after
 *     input[type=range] (wipe)
 *     .variant-btn[data-view=orig-meta|meta-nometa] (optional)
 *     [data-rv-badge], .seg-btn[data-verdict=pass|maybe|fail],
 *     [data-comment], [data-save]
 *   #state-chips .chip[data-state], #f-reason, #f-flag, #f-mode, #f-review,
 *   #f-search, #f-sort, #gallery-grid, #showing, #empty-note
 *   #lightbox, #lb-body, #lb-title, #lb-meta, #lb-orig, #lb-final, #lb-without,
 *   #lb-diff, #pane-orig, #pane-final, #pane-without, #pane-diff, #lb-final-cap,
 *   #lb-close
 *   #loupe, #loupe-zoom
 */
(function () {
  var cards = Array.prototype.slice.call(document.querySelectorAll('.photo-card'));
  if (!cards.length) return;
  var grid = document.getElementById('gallery-grid');
  var empty = document.getElementById('empty-note');
  var showing = document.getElementById('showing');
  var fr = document.getElementById('f-reason');
  var ff = document.getElementById('f-flag');
  var fm = document.getElementById('f-mode');
  var frev = document.getElementById('f-review');
  var fq = document.getElementById('f-search');
  var fsort = document.getElementById('f-sort');
  var chips = Array.prototype.slice.call(document.querySelectorAll('#state-chips .chip'));
  var activeChip = document.querySelector('#state-chips .chip.active');
  var state = (activeChip && activeChip.dataset.state) || 'all';
  var lb = document.getElementById('lightbox');
  var lbBody = document.getElementById('lb-body');
  var lbOrig = document.getElementById('lb-orig');
  var lbFinal = document.getElementById('lb-final');
  var lbWithout = document.getElementById('lb-without');
  var lbDiff = document.getElementById('lb-diff');
  var paneWithout = document.getElementById('pane-without');
  var paneDiff = document.getElementById('pane-diff');
  var lbFinalCap = document.getElementById('lb-final-cap');
  var lbWithoutCap = document.getElementById('lb-without-cap');
  var lbDiffCap = document.getElementById('lb-diff-cap');
  var lbTitle = document.getElementById('lb-title');
  var lbMeta = document.getElementById('lb-meta');

  // ---- reviews (auto-save to /api/reviews) ----
  var reviews = {};
  var saveTimers = {};
  var saveSeq = {};
  function reviewOf(id) { return reviews[id] || {}; }
  function badgeFor(r) {
    if (r && r.verdict) return r.verdict;
    if (r && r.comment) return 'note';
    return '';
  }
  function setSaveState(card, text, isErr) {
    var s = card.querySelector('[data-save]');
    if (!s) return;
    s.textContent = text;
    s.className = 'save-state' + (isErr ? ' err' : '');
  }
  function setReviewUI(card, r) {
    card.querySelectorAll('.seg-btn').forEach(function (btn) {
      btn.classList.toggle('active', btn.dataset.verdict === (r.verdict || ''));
    });
    var badge = card.querySelector('[data-rv-badge]');
    if (badge) {
      badge.textContent = badgeFor(r);
      badge.className = 'rv-badge' + (r.verdict ? ' ' + r.verdict : (r.comment ? ' note' : ''));
    }
  }
  function updateReviewCounts() {
    if (!frev) return;
    var counts = { all: cards.length, unreviewed: 0, pass: 0, maybe: 0, fail: 0, commented: 0 };
    cards.forEach(function (card) {
      var r = reviewOf(card.dataset.tag);
      if (!r.verdict && !r.comment) counts.unreviewed++;
      if (r.verdict === 'pass') counts.pass++;
      if (r.verdict === 'maybe') counts.maybe++;
      if (r.verdict === 'fail') counts.fail++;
      if (r.comment) counts.commented++;
    });
    var labels = { all: 'All reviews', unreviewed: 'Unreviewed', pass: 'Pass', maybe: 'Maybe', fail: 'Fail', commented: 'Commented' };
    Array.prototype.forEach.call(frev.options, function (o) {
      if (counts[o.value] !== undefined) o.textContent = labels[o.value] + ' (' + counts[o.value] + ')';
    });
  }
  function persistReview(card) {
    var id = card.dataset.tag;
    var r = reviewOf(id);
    var payload = { id: id, verdict: r.verdict || '', comment: r.comment || '' };
    var seq = (saveSeq[id] || 0) + 1;
    saveSeq[id] = seq;
    setSaveState(card, 'Saving...');
    fetch('/api/reviews', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    }).then(function (resp) {
      return resp.json().then(function (j) { return { ok: resp.ok, j: j }; });
    }).then(function (res) {
      if (!res.ok || !res.j.ok) throw new Error((res.j && res.j.error) || 'save failed');
      if (saveSeq[id] !== seq) return;
      var t = new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
      setSaveState(card, 'Saved ' + t);
    }).catch(function (err) {
      if (saveSeq[id] !== seq) return;
      setSaveState(card, 'Not saved: ' + err.message, true);
    });
  }
  function writeReview(card, patch, delay) {
    var id = card.dataset.tag;
    var prev = reviewOf(id);
    var next = {
      verdict: patch.verdict !== undefined ? patch.verdict : (prev.verdict || ''),
      comment: patch.comment !== undefined ? patch.comment : (prev.comment || '')
    };
    if (next.verdict || next.comment) reviews[id] = next; else delete reviews[id];
    setReviewUI(card, next);
    updateReviewCounts();
    clearTimeout(saveTimers[id]);
    saveTimers[id] = setTimeout(function () { persistReview(card); }, delay || 0);
  }
  function syncReviewUI() {
    cards.forEach(function (card) {
      var r = reviewOf(card.dataset.tag);
      setReviewUI(card, r);
      var ta = card.querySelector('[data-comment]');
      if (ta && document.activeElement !== ta) ta.value = r.comment || '';
    });
    updateReviewCounts();
    render();
  }
  function fetchReviews() {
    fetch('/api/reviews', { cache: 'no-store' }).then(function (r) {
      return r.json();
    }).then(function (j) {
      reviews = (j && j.cases) || {};
      syncReviewUI();
    }).catch(function () {
      updateReviewCounts();
    });
  }
  cards.forEach(function (card) {
    card.querySelectorAll('.seg-btn').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var cur = reviewOf(card.dataset.tag).verdict || '';
        var val = btn.dataset.verdict;
        writeReview(card, { verdict: cur === val ? '' : val }, 0);
      });
    });
    var ta = card.querySelector('[data-comment]');
    if (ta) {
      ta.addEventListener('input', function () {
        writeReview(card, { comment: ta.value }, 700);
      });
      ta.addEventListener('blur', function () {
        clearTimeout(saveTimers[card.dataset.tag]);
        persistReview(card);
      });
    }
  });
  var exportBtn = document.getElementById('export-reviews');
  if (exportBtn) {
    exportBtn.addEventListener('click', function () {
      var blob = new Blob([JSON.stringify({ updated_at: new Date().toISOString(), cases: reviews }, null, 2)], { type: 'application/json' });
      var a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = 'reviews.json';
      document.body.appendChild(a);
      a.click();
      setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
    });
  }

  // ---- hover close-up loupe ----
  var loupe = document.getElementById('loupe');
  var loupeBefore = document.getElementById('loupe-before');
  var loupeAfter = document.getElementById('loupe-after');
  var loupeZoomEl = document.getElementById('loupe-zoom');
  var loupeZoom = 4.5;
  var loupeTarget = null;
  var LOUPE_MIN = 1.5;
  var LOUPE_MAX = 12;
  var shiftWheelActive = false;
  function clamp(v, a, b) { return Math.max(a, Math.min(b, v)); }
  function loupeSize() { return window.innerWidth <= 700 ? 150 : 220; }
  function eventImageInfo(container, img, e) {
    if (!img || !img.src || !img.naturalWidth || !img.naturalHeight) return null;
    var r = container.getBoundingClientRect();
    if (!r.width || !r.height) return null;
    var scale = Math.min(r.width / img.naturalWidth, r.height / img.naturalHeight);
    var w = img.naturalWidth * scale;
    var h = img.naturalHeight * scale;
    var left = r.left + (r.width - w) / 2;
    var top = r.top + (r.height - h) / 2;
    var fx = (e.clientX - left) / w;
    var fy = (e.clientY - top) / h;
    if (fx < 0 || fx > 1 || fy < 0 || fy > 1) return null;
    return { container: container, fx: fx, fy: fy, w: w, h: h };
  }
  function drawLoupe() {
    if (!loupe || !loupeTarget) return;
    var t = loupeTarget;
    var size = loupeSize();
    var zoom = loupeZoom;
    var bgW = t.w * zoom;
    var bgH = t.h * zoom;
    var px = size / 2 - t.fx * bgW;
    var py = size / 2 - t.fy * bgH;
    if (loupeBefore && loupeAfter) {
      loupeBefore.style.backgroundSize = bgW + 'px ' + bgH + 'px';
      loupeBefore.style.backgroundPosition = px + 'px ' + py + 'px';
      loupeAfter.style.backgroundSize = bgW + 'px ' + bgH + 'px';
      loupeAfter.style.backgroundPosition = px + 'px ' + py + 'px';
      if (t.single) {
        loupeBefore.style.backgroundImage = 'none';
        loupeBefore.style.clipPath = 'inset(0px 0px 0px 0px)';
        loupeAfter.style.backgroundImage = 'url("' + t.after.src + '")';
        loupeAfter.style.clipPath = 'none';
      } else {
        loupeBefore.style.backgroundImage = 'url("' + t.before.src + '")';
        loupeAfter.style.backgroundImage = 'url("' + t.after.src + '")';
        var boundary = size / 2 + (t.split - t.fx) * t.w * zoom;
        var cut = clamp(boundary, 0, size);
        loupeBefore.style.clipPath = 'inset(0px ' + (size - cut) + 'px 0px 0px)';
        loupeAfter.style.clipPath = 'inset(0px 0px 0px ' + cut + 'px)';
      }
    }
    if (loupeZoomEl) loupeZoomEl.textContent = zoom.toFixed(1) + '\u00d7';
    var r = t.container.getBoundingClientRect();
    var gap = 8;
    var x = clamp(r.right - size - gap, gap, window.innerWidth - size - gap);
    var y = clamp(r.bottom - size - gap, gap, window.innerHeight - size - gap);
    loupe.style.left = x + 'px';
    loupe.style.top = y + 'px';
    loupe.classList.add('show');
    loupe.setAttribute('aria-hidden', 'false');
  }
  function hideLoupe() {
    loupeTarget = null;
    if (loupe) {
      loupe.classList.remove('show');
      loupe.setAttribute('aria-hidden', 'true');
    }
  }
  var loupeConfigs = new Map();
  function updateLoupeAt(container, e) {
    var cfg = loupeConfigs.get(container);
    if (!cfg) return;
    var info = cfg.getInfo(e);
    if (!info || !info.after) { hideLoupe(); return; }
    var t = eventImageInfo(container, info.after, e);
    if (!t) { hideLoupe(); return; }
    loupeTarget = {
      container: container,
      fx: t.fx,
      fy: t.fy,
      w: t.w,
      h: t.h,
      single: !!info.single,
      before: info.before || null,
      after: info.after,
      split: typeof info.split === 'number' ? info.split : 0.5
    };
    drawLoupe();
  }
  function attachLoupe(container, getInfo, onMove) {
    if (!loupe) return;
    loupeConfigs.set(container, { getInfo: getInfo, x: 0, y: 0, inside: false });
    container.addEventListener('pointermove', function (e) {
      if (e.pointerType === 'touch') return;
      var cfg = loupeConfigs.get(container);
      if (cfg) { cfg.x = e.clientX; cfg.y = e.clientY; cfg.inside = true; }
      if (onMove) onMove(e);
      updateLoupeAt(container, e);
    });
    container.addEventListener('pointerleave', function () {
      var cfg = loupeConfigs.get(container);
      if (cfg) cfg.inside = false;
      hideLoupe();
    });
    container.addEventListener('pointercancel', function () {
      var cfg = loupeConfigs.get(container);
      if (cfg) cfg.inside = false;
      hideLoupe();
    });
  }
  function refreshLoupe(container) {
    var cfg = loupeConfigs.get(container);
    if (!cfg || !cfg.inside || !loupeTarget || loupeTarget.container !== container) return;
    updateLoupeAt(container, { clientX: cfg.x, clientY: cfg.y });
  }
  function zoomLoupeBy(deltaY) {
    loupeZoom = clamp(loupeZoom * Math.exp(-deltaY * 0.0015), LOUPE_MIN, LOUPE_MAX);
    if (loupeTarget) drawLoupe();
  }
  window.addEventListener('scroll', hideLoupe, true);
  window.addEventListener('blur', function () {
    hideLoupe();
    shiftWheelActive = false;
  });
  document.addEventListener('keyup', function (e) {
    if (e.key === 'Shift') shiftWheelActive = false;
  });

  // ---- wipe cards, variant toggle, lightbox ----
  var wipeUpdaters = [];
  window.addEventListener('resize', function () {
    wipeUpdaters.forEach(function (fn) { fn(); });
  });
  cards.forEach(function (card) {
    var compare = card.querySelector('.compare');
    var before = card.querySelector('.before');
    var after = card.querySelector('.after');
    var slider = card.querySelector('input[type="range"]');
    var tagBefore = card.querySelector('.tag-before');
    var tagAfter = card.querySelector('.tag-after');
    var changed = card.dataset.changed === '1';
    if (slider) slider.step = 'any';

    function wipeState() {
      var v = Number(slider ? slider.value : 50);
      var bL = tagBefore ? tagBefore.textContent : 'Before';
      var aL = tagAfter ? tagAfter.textContent : 'After';
      var bPct = Math.round(v);
      var aPct = 100 - bPct;
      var el = card.querySelector('[data-wipe-state]');
      if (tagBefore) tagBefore.classList.toggle('tag-dim', v < 50);
      if (tagAfter) tagAfter.classList.toggle('tag-dim', v > 50);
      if (!el) return;
      if (v >= 96) el.textContent = 'Showing: ' + bL + ' (' + bPct + '%)';
      else if (v <= 4) el.textContent = 'Showing: ' + aL + ' (' + aPct + '%)';
      else if (v > 50) el.textContent = 'Showing: mostly ' + bL + ' (' + bPct + '%)';
      else if (v < 50) el.textContent = 'Showing: mostly ' + aL + ' (' + aPct + '%)';
      else el.textContent = 'Split 50/50: ' + bL + ' / ' + aL;
      el.classList.toggle('at-edge', v <= 4 || v >= 96);
    }

    function imageGeometry() {
      if (!compare) return null;
      var r = compare.getBoundingClientRect();
      if (!r.width || !r.height) return null;
      var ref = (after && after.naturalWidth) ? after : before;
      var nw = (ref && ref.naturalWidth) || 1;
      var nh = (ref && ref.naturalHeight) || 1;
      var scale = Math.min(r.width / nw, r.height / nh);
      var dispW = nw * scale;
      var dispH = nh * scale;
      return {
        width: r.width,
        height: r.height,
        dispW: dispW,
        dispH: dispH,
        offX: (r.width - dispW) / 2,
        offY: (r.height - dispH) / 2
      };
    }

    function updateWipeClip() {
      if (!compare || !before || !after) return;
      var g = imageGeometry();
      if (!g) return;
      var v = clamp(Number(slider ? slider.value : 50), 0, 100) / 100;
      var splitX = g.offX + g.dispW * v;
      var top = g.offY;
      var bottomInset = g.height - (g.offY + g.dispH);
      var rightEdge = g.offX + g.dispW;
      before.style.clipPath = 'inset(' + top + 'px ' + (g.width - splitX) + 'px ' + bottomInset + 'px ' + g.offX + 'px)';
      after.style.clipPath = 'inset(' + top + 'px ' + (g.width - rightEdge) + 'px ' + bottomInset + 'px ' + splitX + 'px)';
      compare.style.setProperty('--split', (v * 100) + '%');
    }

    function applyWipe() {
      updateWipeClip();
      wipeState();
      if (compare) refreshLoupe(compare);
    }
    wipeUpdaters.push(updateWipeClip);
    [before, after].forEach(function (img) {
      if (img) {
        img.addEventListener('load', function () {
          updateWipeClip();
          if (compare) refreshLoupe(compare);
        });
      }
    });
    if (slider) {
      slider.addEventListener('input', applyWipe);
      applyWipe();
    }

    function setWipeFromPointer(e) {
      if (!slider || !compare) return;
      var r = compare.getBoundingClientRect();
      var g = imageGeometry();
      if (!g || !r.width) return;
      var frac = (e.clientX - r.left - g.offX) / g.dispW;
      slider.value = clamp(frac * 100, 0, 100);
      applyWipe();
    }

    var variantBtns = Array.prototype.slice.call(card.querySelectorAll('.variant-btn'));
    variantBtns.forEach(function (btn) {
      btn.addEventListener('click', function (e) {
        e.stopPropagation();
        variantBtns.forEach(function (b) { b.classList.remove('active'); });
        btn.classList.add('active');
        if (btn.dataset.beforeSrc !== undefined || btn.dataset.afterSrc !== undefined) {
          if (before) before.src = btn.dataset.beforeSrc || card.dataset['orig'];
          if (after) after.src = btn.dataset.afterSrc || card.dataset['with'] || card.dataset['orig'];
          if (tagBefore) tagBefore.textContent = btn.dataset.beforeLabel || 'Before';
          if (tagAfter) tagAfter.textContent = btn.dataset.afterLabel || 'After';
        } else if (btn.dataset.view === 'meta-nometa') {
          if (before) before.src = card.dataset['with'] || card.dataset['orig'];
          if (after) after.src = card.dataset['without'] || card.dataset['with'] || card.dataset['orig'];
          if (tagBefore) tagBefore.textContent = 'With meta';
          if (tagAfter) tagAfter.textContent = 'Without meta';
        } else {
          if (before) before.src = card.dataset['orig'] || card.dataset['with'];
          if (after) after.src = card.dataset['with'] || card.dataset['orig'];
          if (tagBefore) tagBefore.textContent = 'Original';
          if (tagAfter) tagAfter.textContent = 'With meta';
        }
        if (slider) slider.value = 50;
        applyWipe();
      });
    });

    if (compare) {
      attachLoupe(compare, function () {
        var split = slider ? Number(slider.value) / 100 : 0.5;
        return { single: false, before: before, after: after, split: split };
      }, function (e) {
        if (shiftWheelActive) return;
        if (drag && drag.id === e.pointerId && drag.moved) return;
        setWipeFromPointer(e);
      });
      compare.addEventListener('wheel', function (e) {
        if (e.shiftKey) {
          e.preventDefault();
          shiftWheelActive = true;
          if (!slider) return;
          var delta = clamp(-e.deltaY / 50, -6, 6);
          slider.value = clamp(Number(slider.value) + delta, 0, 100);
          applyWipe();
        } else if (e.ctrlKey || e.metaKey) {
          e.preventDefault();
          zoomLoupeBy(e.deltaY);
        }
      }, { passive: false });

      var drag = null;
      compare.addEventListener('pointerdown', function (e) {
        if (e.button !== undefined && e.button !== 0) return;
        drag = { id: e.pointerId, startX: e.clientX, startY: e.clientY, moved: false };
        try { compare.setPointerCapture(e.pointerId); } catch (err) {}
      });
      compare.addEventListener('pointermove', function (e) {
        if (!drag || drag.id !== e.pointerId) return;
        if (!drag.moved && Math.abs(e.clientX - drag.startX) + Math.abs(e.clientY - drag.startY) < 3) return;
        drag.moved = true;
        compare.classList.add('scrubbing');
        setWipeFromPointer(e);
      });
      function endDrag(e) {
        if (!drag || drag.id !== e.pointerId) return;
        var moved = drag.moved;
        drag = null;
        compare.classList.remove('scrubbing');
        try { compare.releasePointerCapture(e.pointerId); } catch (err) {}
        if (moved) {
          compare.dataset.suppressClick = '1';
          setTimeout(function () { delete compare.dataset.suppressClick; }, 250);
        }
      }
      compare.addEventListener('pointerup', endDrag);
      compare.addEventListener('pointercancel', endDrag);
    }

    function open() {
      if (!lb) return;
      hideLoupe();
      lbTitle.textContent = card.dataset.tag;
      var label = card.dataset.stateLabel || (changed ? 'CHANGED' : 'IDENTICAL');
      lbMeta.textContent = label + ' - ' + (card.dataset.part || '') + ' - ' + (card.dataset.mode || '') +
        (card.dataset.reasons ? ' - ' + card.dataset.reasons : '');
      lbOrig.src = card.dataset['orig'] || '';
      lbFinal.src = card.dataset['with'] || '';
      if (lbFinalCap) lbFinalCap.textContent = card.dataset.labelFinal || 'With meta';
      if (lbWithoutCap) lbWithoutCap.textContent = card.dataset.labelWithout || 'Without meta';
      if (lbDiffCap) lbDiffCap.textContent = card.dataset.labelDiff || 'Diff';
      if (changed) {
        lbBody.className = 'lightbox-body four';
        if (paneWithout) paneWithout.hidden = false;
        if (paneDiff) paneDiff.hidden = !card.dataset['diffimg'];
        lbWithout.src = card.dataset['without'] || '';
        lbDiff.src = card.dataset['diffimg'] || '';
      } else {
        lbBody.className = 'lightbox-body two';
        if (paneWithout) paneWithout.hidden = true;
        if (paneDiff) paneDiff.hidden = true;
        lbWithout.src = '';
        lbDiff.src = '';
      }
      lb.classList.add('show');
      lb.setAttribute('aria-hidden', 'false');
    }
    if (compare) {
      compare.addEventListener('click', function (e) {
        if (compare.dataset.suppressClick === '1') {
          e.preventDefault();
          return;
        }
        open();
      });
      compare.addEventListener('keydown', function (e) {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); open(); }
      });
    }
  });

  if (lb) {
    Array.prototype.forEach.call(lb.querySelectorAll('.lb-pane'), function (pane) {
      attachLoupe(pane, function () {
        return { single: true, after: pane.querySelector('img') };
      });
      pane.addEventListener('wheel', function (e) {
        if (loupeTarget && loupeTarget.container === pane) {
          e.preventDefault();
          zoomLoupeBy(e.deltaY);
        }
      }, { passive: false });
    });
    document.getElementById('lb-close').addEventListener('click', closeLb);
    lb.addEventListener('click', function (e) { if (e.target === lb) closeLb(); });
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && lb.classList.contains('show')) closeLb();
    });
  }
  function closeLb() {
    if (!lb) return;
    hideLoupe();
    lb.classList.remove('show');
    lb.setAttribute('aria-hidden', 'true');
    if (lbOrig) lbOrig.src = '';
    if (lbFinal) lbFinal.src = '';
    if (lbWithout) lbWithout.src = '';
    if (lbDiff) lbDiff.src = '';
  }

  // ---- filters / sort ----
  function matches(card) {
    var changed = card.dataset.changed === '1';
    if (state === 'changed' && !changed) return false;
    if (state === 'big' && Number(card.dataset.diff || 0) < 0.01) return false;
    if (state === 'hanger' && (card.dataset.flag || '').indexOf('hanger_apparel') === -1) return false;
    if (state === 'text' && (card.dataset.flag || '').indexOf('text_product') === -1) return false;
    if (state && ['changed', 'big', 'hanger', 'text', 'all'].indexOf(state) === -1) {
      var tags = ' ' + (card.dataset.tags || '') + ' ';
      if (tags.indexOf(' ' + state + ' ') === -1) return false;
    }
    if (fr && fr.value && (' ' + (card.dataset.reasons || '') + ' ').indexOf(' ' + fr.value + ' ') === -1) return false;
    if (ff && ff.value && card.dataset.flag !== ff.value) return false;
    if (fm && fm.value && card.dataset.mode !== fm.value) return false;
    if (frev && frev.value) {
      var r = reviewOf(card.dataset.tag);
      if (frev.value === 'unreviewed' && (r.verdict || r.comment)) return false;
      if (frev.value === 'commented' && !r.comment) return false;
      if (frev.value !== 'unreviewed' && frev.value !== 'commented' && r.verdict !== frev.value) return false;
    }
    var q = fq ? fq.value.trim().toLowerCase() : '';
    if (q && (card.dataset.search || '').indexOf(q) === -1) return false;
    return true;
  }
  function render() {
    var shown = 0;
    cards.forEach(function (card) {
      var ok = matches(card);
      card.hidden = !ok;
      if (ok) shown += 1;
    });
    if (showing) showing.textContent = shown + ' of ' + cards.length + ' shown';
    if (empty) empty.classList.toggle('show', shown === 0);
  }
  function sortCards() {
    var mode = fsort ? fsort.value : 'default';
    var ordered = cards.slice().sort(function (a, b) {
      if (mode === 'tag') return a.dataset.tag.localeCompare(b.dataset.tag);
      if (mode === 'diff') {
        var d = Number(b.dataset.diff || 0) - Number(a.dataset.diff || 0);
        if (d) return d;
        return a.dataset.tag.localeCompare(b.dataset.tag);
      }
      if (mode === 'flag') {
        var f = (a.dataset.flag || '').localeCompare(b.dataset.flag || '');
        if (f) return f;
        return a.dataset.tag.localeCompare(b.dataset.tag);
      }
      var oa = Number(a.dataset.order || 0);
      var ob = Number(b.dataset.order || 0);
      if (oa !== ob) return oa - ob;
      if (a.dataset.changed !== b.dataset.changed) return a.dataset.changed === '1' ? -1 : 1;
      return a.dataset.tag.localeCompare(b.dataset.tag);
    });
    if (grid) ordered.forEach(function (card) { grid.appendChild(card); });
  }
  chips.forEach(function (chip) {
    chip.addEventListener('click', function () {
      chips.forEach(function (c) { c.classList.remove('active'); });
      chip.classList.add('active');
      state = chip.dataset.state || 'all';
      render();
    });
  });
  [fr, ff, fm, frev, fq].forEach(function (el) {
    if (!el) return;
    el.addEventListener('input', render);
    el.addEventListener('change', render);
  });
  if (fsort) fsort.addEventListener('change', function () { sortCards(); render(); });

  sortCards();
  updateReviewCounts();
  render();
  fetchReviews();
})();
