import {element} from "./transport.js";

const byPosition = point => `${point.x},${point.y}`;

export function paint(data, onPoint) {
  const grid = element("grid");
  grid.replaceChildren();
  if (!data) return;
  const {window: {x, y, width, height}, points, counts} = data;
  const values = new Map(points.map(point => [byPosition(point), point]));
  grid.style.setProperty("--columns", Math.min(width, 40));
  element("counts").textContent = `遮点 ${counts.masked}　显式放行 ${counts.explicit_pass}　无标记 ${counts.unmarked}`;
  if (width > 40 || height > 32) {
    const note = document.createElement("p");
    note.textContent = "窗口已读取。缩至 40 × 32 以内可逐点查看。";
    grid.append(note);
    return;
  }
  const cells = document.createDocumentFragment();
  for (let row = y; row < y + height; row++) {
    for (let column = x; column < x + width; column++) {
      const point = values.get(`${column},${row}`);
      const cell = document.createElement("button");
      const kind = !point ? "empty" : point.masked ? point.source : "pass";
      cell.type = "button";
      cell.className = `cell ${kind}`;
      cell.title = `${column}, ${row}${point ? ` · ${point.reason}` : " · 无标记"}`;
      cell.setAttribute("aria-label", cell.title);
      cell.addEventListener("click", () => onPoint(column, row, point));
      cells.append(cell);
    }
  }
  grid.append(cells);
}
