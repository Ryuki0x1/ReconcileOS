import { useEffect, useRef, type MouseEvent as ReactMouseEvent, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { X } from "lucide-react";

type ModalVariant = "center" | "drawer-right" | "drawer-queue";

interface ModalProps {
  variant: ModalVariant;
  title: string;
  titleId: string;
  onClose: () => void;
  children: ReactNode;
}

const FOCUSABLE_SELECTOR = [
  "a[href]",
  "button:not([disabled])",
  "input:not([disabled]):not([type='hidden'])",
  "select:not([disabled])",
  "textarea:not([disabled])",
  "summary",
  "[tabindex]:not([tabindex='-1'])",
].join(",");

function getFocusable(container: HTMLElement): HTMLElement[] {
  return Array.from(container.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter(
    (element) =>
      element.getAttribute("aria-hidden") !== "true" &&
      element.getClientRects().length > 0 &&
      !element.hasAttribute("hidden"),
  );
}

export function Modal({ variant, title, titleId, onClose, children }: ModalProps) {
  const dialogRef = useRef<HTMLDivElement | null>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => {
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const dialogNode = dialogRef.current;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";

    if (dialogNode) {
      const focusable = getFocusable(dialogNode);
      (focusable[0] ?? dialogNode).focus({ preventScroll: true });
    }

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        onCloseRef.current();
        return;
      }
      if (event.key !== "Tab" || !dialogNode) {
        return;
      }
      const focusable = getFocusable(dialogNode);
      if (focusable.length === 0) {
        event.preventDefault();
        dialogNode.focus({ preventScroll: true });
        return;
      }
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      const active = document.activeElement;
      if (!dialogNode.contains(active)) {
        event.preventDefault();
        first.focus();
        return;
      }
      if (event.shiftKey && active === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && active === last) {
        event.preventDefault();
        first.focus();
      }
    };

    document.addEventListener("keydown", handleKeyDown, true);
    return () => {
      document.removeEventListener("keydown", handleKeyDown, true);
      document.body.style.overflow = previousOverflow;
      if (opener && document.contains(opener)) {
        opener.focus({ preventScroll: true });
      }
    };
  }, []);

  const handleBackdropMouseDown = (event: ReactMouseEvent<HTMLDivElement>) => {
    if (event.target === event.currentTarget) {
      onCloseRef.current();
    }
  };

  const dialog =
    variant === "center" ? (
      <div className="modal-backdrop modal-center-wrap" onMouseDown={handleBackdropMouseDown}>
        <div
          ref={dialogRef}
          className="modal-center"
          role="dialog"
          aria-modal="true"
          aria-labelledby={titleId}
          tabIndex={-1}
        >
          <div className="row-between">
            <h2 id={titleId}>{title}</h2>
            <button
              type="button"
              className="btn btn-quiet btn-icon"
              aria-label={`Close ${title}`}
              onClick={() => onCloseRef.current()}
            >
              <X size={16} aria-hidden="true" />
            </button>
          </div>
          {children}
        </div>
      </div>
    ) : (
      <div className="modal-backdrop" onMouseDown={handleBackdropMouseDown}>
        <div
          ref={dialogRef}
          className={`drawer ${variant === "drawer-queue" ? "drawer-queue" : "drawer-right"}`}
          role="dialog"
          aria-modal="true"
          aria-labelledby={titleId}
          tabIndex={-1}
        >
          <div className="drawer-header">
            <h2 id={titleId}>{title}</h2>
            <button
              type="button"
              className="btn btn-quiet btn-icon"
              aria-label={`Close ${title}`}
              onClick={() => onCloseRef.current()}
            >
              <X size={16} aria-hidden="true" />
            </button>
          </div>
          <div className="drawer-body">{children}</div>
        </div>
      </div>
    );

  return createPortal(dialog, document.body);
}
