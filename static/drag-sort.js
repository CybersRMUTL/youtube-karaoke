/**
 * Touch & mouse drag-and-drop queue sorter using Pointer Events.
 * Works on desktop mice and mobile touchscreens without external dependencies.
 */
export function enableQueueDragSort(listEl, { onReorder }) {
  let activeItem = null;
  let startIdx = -1;

  listEl.addEventListener("pointerdown", (e) => {
    const handle = e.target.closest(".drag-handle");
    if (!handle || !listEl.contains(handle)) return;
    const item = handle.closest("li[data-queue-id]");
    if (!item) return;

    e.preventDefault();
    activeItem = item;
    startIdx = Array.from(listEl.children).indexOf(item);
    item.classList.add("dragging");
    handle.setPointerCapture?.(e.pointerId);
  });

  listEl.addEventListener("pointermove", (e) => {
    if (!activeItem) return;
    const siblings = Array.from(listEl.children).filter((el) => el !== activeItem);
    let inserted = false;

    for (const sib of siblings) {
      const rect = sib.getBoundingClientRect();
      const midY = rect.top + rect.height / 2;
      if (e.clientY < midY) {
        if (sib.previousElementSibling !== activeItem) {
          listEl.insertBefore(activeItem, sib);
        }
        inserted = true;
        break;
      }
    }

    if (!inserted && listEl.lastElementChild !== activeItem) {
      listEl.appendChild(activeItem);
    }
  });

  function finishDrag() {
    if (!activeItem) return;
    const item = activeItem;
    activeItem = null;
    item.classList.remove("dragging");

    const newIdx = Array.from(listEl.children).indexOf(item);
    const queueId = item.dataset.queueId;
    if (queueId && newIdx !== -1 && newIdx !== startIdx) {
      onReorder(queueId, newIdx);
    }
    startIdx = -1;
  }

  listEl.addEventListener("pointerup", finishDrag);
  listEl.addEventListener("pointercancel", finishDrag);
}
