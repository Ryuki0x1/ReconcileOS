export interface LinkedAbort {
  controller: AbortController;
  cleanup: () => void;
}

export function createLinkedAbort(parent?: AbortSignal): LinkedAbort {
  const controller = new AbortController();
  const onAbort = () => controller.abort();
  if (parent) {
    if (parent.aborted) {
      controller.abort();
    } else {
      parent.addEventListener("abort", onAbort, { once: true });
    }
  }
  return {
    controller,
    cleanup: () => {
      if (parent) {
        parent.removeEventListener("abort", onAbort);
      }
    },
  };
}
