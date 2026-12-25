import { useEffect, useMemo, useRef, useState } from "react";

export interface CommandPaletteItem {
  id: string;
  label: string;
  hint: string;
  keywords?: string;
  onSelect: () => void;
}

export interface CommandPaletteProps {
  open: boolean;
  items: CommandPaletteItem[];
  onClose: () => void;
}

export function CommandPalette({ open, items, onClose }: CommandPaletteProps) {
  const dialogRef = useRef<HTMLDialogElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const onCloseRef = useRef(onClose);
  const [query, setQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);

  useEffect(() => {
    onCloseRef.current = onClose;
  }, [onClose]);

  const filteredItems = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return items;
    return items.filter((item) =>
      `${item.label} ${item.hint} ${item.keywords ?? ""}`.toLowerCase().includes(q)
    );
  }, [items, query]);

  useEffect(() => {
    setActiveIndex(0);
  }, [query, open]);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;

    if (open) {
      setQuery("");
      setActiveIndex(0);
      if (!dialog.open) {
        if (typeof dialog.showModal === "function") {
          dialog.showModal();
        } else {
          dialog.setAttribute("open", "");
        }
      }
      inputRef.current?.focus();
    } else if (dialog.open || dialog.hasAttribute("open")) {
      if (typeof dialog.close === "function") {
        dialog.close();
      } else {
        dialog.removeAttribute("open");
      }
    }
  }, [open]);

  // Native <dialog> close + progressive-enhancement light-dismiss fallback when closedBy unsupported
  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;

    const handleClose = () => {
      dialog.returnValue = "";
      onCloseRef.current();
    };

    const handleCancel = (ev: Event) => {
      ev.preventDefault();
      if (typeof dialog.close === "function") {
        dialog.close();
      } else {
        dialog.removeAttribute("open");
        onCloseRef.current();
      }
    };

    dialog.addEventListener("close", handleClose);
    dialog.addEventListener("cancel", handleCancel);

    let cleanupPointer: (() => void) | null = null;
    const supportsClosedBy =
      typeof HTMLDialogElement !== "undefined" && "closedBy" in HTMLDialogElement.prototype;

    if (!supportsClosedBy) {
      let pressedOutside = false;
      const isOutside = (ev: PointerEvent) => {
        const r = dialog.getBoundingClientRect();
        return (
          ev.clientX < r.left ||
          ev.clientX > r.right ||
          ev.clientY < r.top ||
          ev.clientY > r.bottom
        );
      };
      const onPointerDown = (ev: PointerEvent) => {
        pressedOutside = isOutside(ev);
      };
      const onPointerUp = (ev: PointerEvent) => {
        if (pressedOutside && isOutside(ev) && dialog.open) {
          if (typeof dialog.close === "function") {
            dialog.close();
          } else {
            dialog.removeAttribute("open");
            onCloseRef.current();
          }
        }
      };
      dialog.addEventListener("pointerdown", onPointerDown);
      dialog.addEventListener("pointerup", onPointerUp);
      cleanupPointer = () => {
        dialog.removeEventListener("pointerdown", onPointerDown);
        dialog.removeEventListener("pointerup", onPointerUp);
      };
    }

    return () => {
      dialog.removeEventListener("close", handleClose);
      dialog.removeEventListener("cancel", handleCancel);
      cleanupPointer?.();
    };
  }, []);

  const executeItem = (item: CommandPaletteItem) => {
    const dialog = dialogRef.current;
    if (dialog && typeof dialog.close === "function" && dialog.open) {
      dialog.close();
    } else {
      dialog?.removeAttribute("open");
      onClose();
    }
    item.onSelect();
  };

  const handleKeyDown = (ev: React.KeyboardEvent<HTMLInputElement>) => {
    if (ev.key === "ArrowDown") {
      ev.preventDefault();
      if (filteredItems.length > 0) {
        setActiveIndex((prev) => (prev + 1) % filteredItems.length);
      }
    } else if (ev.key === "ArrowUp") {
      ev.preventDefault();
      if (filteredItems.length > 0) {
        setActiveIndex((prev) => (prev - 1 + filteredItems.length) % filteredItems.length);
      }
    } else if (ev.key === "Enter") {
      const target = filteredItems[activeIndex];
      if (target) {
        ev.preventDefault();
        executeItem(target);
      }
    } else if (ev.key === "Escape") {
      ev.preventDefault();
      const dialog = dialogRef.current;
      if (dialog && typeof dialog.close === "function" && dialog.open) {
        dialog.close();
      } else {
        dialog?.removeAttribute("open");
        onClose();
      }
    }
  };

  return (
    <dialog
      ref={dialogRef}
      className="cmd-dialog"
      aria-labelledby="cmd-palette-title"
      {...({ closedby: "any" } as Record<string, string>)}
    >
      <div className="cmd-dialog-header">
        <svg className="studio-ico cmd-search-ico" viewBox="0 0 24 24" aria-hidden="true">
          <circle cx="11" cy="11" r="7" />
          <line x1="21" y1="21" x2="16.65" y2="16.65" />
        </svg>
        <h1 id="cmd-palette-title" className="sr-only">
          Tìm nhanh màn hình và lệnh
        </h1>
        <input
          ref={inputRef}
          type="search"
          className="cmd-dialog-input"
          aria-label="Tìm nhanh lệnh"
          placeholder="Tìm màn hình, giao diện hoặc lệnh"
          value={query}
          onChange={(ev) => setQuery(ev.target.value)}
          onKeyDown={handleKeyDown}
        />
        <button
          type="button"
          className="cmd-esc-btn"
          onClick={() => {
            const dialog = dialogRef.current;
            if (dialog && typeof dialog.close === "function" && dialog.open) {
              dialog.close();
            } else {
              dialog?.removeAttribute("open");
              onClose();
            }
          }}
        >
          Esc
        </button>
      </div>

      <div className="cmd-dialog-list" role="listbox" aria-label="Kết quả tìm nhanh">
        {filteredItems.length === 0 ? (
          <div className="cmd-dialog-empty">Không tìm thấy lệnh phù hợp</div>
        ) : (
          filteredItems.map((item, idx) => {
            const isSelected = idx === activeIndex;
            return (
              <button
                key={item.id}
                type="button"
                role="option"
                aria-selected={isSelected}
                className={`cmd-dialog-item${isSelected ? " is-active" : ""}`}
                onMouseEnter={() => setActiveIndex(idx)}
                onClick={() => executeItem(item)}
              >
                <span className="cmd-item-label">{item.label}</span>
                <span className="cmd-item-hint">{item.hint}</span>
              </button>
            );
          })
        )}
      </div>
    </dialog>
  );
}
