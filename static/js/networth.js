// Hover tooltip for the net worth chart. Delegated from document so it keeps
// working after htmx swaps the chart for a different range.
(() => {
  const nearestDot = (svg, clientX) => {
    let best = null;
    let bestDistance = Infinity;
    for (const dot of svg.querySelectorAll(".nw-dot")) {
      const box = dot.getBoundingClientRect();
      const distance = Math.abs(box.left + box.width / 2 - clientX);
      if (distance < bestDistance) {
        best = dot;
        bestDistance = distance;
      }
    }
    return best;
  };

  const clear = (wrap) => {
    wrap.querySelector(".chart-tip").hidden = true;
    wrap.querySelectorAll(".nw-dot.active").forEach((d) => d.classList.remove("active"));
  };

  document.addEventListener("pointermove", (event) => {
    const svg = event.target.closest && event.target.closest(".nw-chart");
    document.querySelectorAll(".chart-wrap").forEach((wrap) => {
      if (!svg || !wrap.contains(svg)) clear(wrap);
    });
    if (!svg) return;

    const wrap = svg.closest(".chart-wrap");
    const tip = wrap.querySelector(".chart-tip");
    const dot = nearestDot(svg, event.clientX);
    if (!dot) return;

    wrap.querySelectorAll(".nw-dot.active").forEach((d) => d.classList.remove("active"));
    dot.classList.add("active");
    const { date, nw, assets, liabilities } = dot.dataset;
    tip.innerHTML = "";
    const add = (cls, text) => {
      const el = document.createElement("div");
      el.className = cls;
      el.textContent = text;
      tip.appendChild(el);
    };
    add("tip-date", date);
    add("tip-nw", nw);
    add("tip-sub", `Assets ${assets} · Debt ${liabilities}`);
    tip.hidden = false;

    const wrapBox = wrap.getBoundingClientRect();
    const dotBox = dot.getBoundingClientRect();
    const x = dotBox.left + dotBox.width / 2 - wrapBox.left;
    const y = dotBox.top - wrapBox.top;
    const left = Math.min(Math.max(x - tip.offsetWidth / 2, 0), wrapBox.width - tip.offsetWidth);
    tip.style.left = `${left}px`;
    tip.style.top = `${Math.max(y - tip.offsetHeight - 12, 0)}px`;
  });
})();
