// Animated background: a network of slowly moving nodes joined by thin lines.
// Purely decorative. It stops moving when the user prefers reduced motion.
(() => {
  const canvas = document.getElementById("bg-canvas");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)");

  const AREA_PER_NODE = 16000;    // px²: lower = denser network
  const MIN_NODES = 40;           // small screens still get a visible network
  const MAX_NODES = 90;
  const SPEED = 0.25;             // px per frame
  const REDUCED_MOTION_FACTOR = 0.4; // slower, not frozen, for people who asked for less motion

  let linkDistance = 150;         // px: nodes closer than this are joined (smaller on phones)

  const NODE_RGB = "125, 175, 255"; // light blue, visible on the black background

  let nodes = [];
  let width = 0;
  let height = 0;
  let frame = null;

  function resize() {
    const ratio = window.devicePixelRatio || 1;
    width = window.innerWidth;
    height = window.innerHeight;
    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(height * ratio);
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);

    linkDistance = Math.max(100, Math.min(150, width * 0.3));
    const wanted = Math.max(MIN_NODES, Math.min(MAX_NODES, Math.round((width * height) / AREA_PER_NODE)));
    while (nodes.length < wanted) {
      const angle = Math.random() * Math.PI * 2;
      nodes.push({
        x: Math.random() * width,
        y: Math.random() * height,
        vx: Math.cos(angle) * SPEED * (0.4 + Math.random()),
        vy: Math.sin(angle) * SPEED * (0.4 + Math.random()),
        r: 1.5 + Math.random() * 1.5,
      });
    }
    nodes.length = wanted;
    draw();
  }

  function step() {
    const factor = reduceMotion.matches ? REDUCED_MOTION_FACTOR : 1;
    for (const n of nodes) {
      n.x += n.vx * factor;
      n.y += n.vy * factor;
      if (n.x < 0 || n.x > width) n.vx *= -1;
      if (n.y < 0 || n.y > height) n.vy *= -1;
    }
  }

  function draw() {
    ctx.clearRect(0, 0, width, height);
    for (let i = 0; i < nodes.length; i++) {
      for (let j = i + 1; j < nodes.length; j++) {
        const dx = nodes[i].x - nodes[j].x;
        const dy = nodes[i].y - nodes[j].y;
        const dist = Math.hypot(dx, dy);
        if (dist < linkDistance) {
          ctx.strokeStyle = `rgba(${NODE_RGB}, ${0.45 * (1 - dist / linkDistance)})`;
          ctx.lineWidth = 1;
          ctx.beginPath();
          ctx.moveTo(nodes[i].x, nodes[i].y);
          ctx.lineTo(nodes[j].x, nodes[j].y);
          ctx.stroke();
        }
      }
    }
    ctx.fillStyle = `rgba(${NODE_RGB}, 0.85)`;
    ctx.shadowColor = `rgba(${NODE_RGB}, 0.9)`;  // soft glow around every node
    ctx.shadowBlur = 8;
    for (const n of nodes) {
      ctx.beginPath();
      ctx.arc(n.x, n.y, n.r, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.shadowBlur = 0;
  }

  function loop() {
    step();
    draw();
    frame = requestAnimationFrame(loop);
  }

  function start() {
    cancelAnimationFrame(frame);
    frame = null;
    frame = requestAnimationFrame(loop);
  }

  let resizeTimer = null;
  window.addEventListener("resize", () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(resize, 150);
  });

  resize();
  start();
})();
