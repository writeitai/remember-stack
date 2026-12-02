"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Search } from "lucide-react";
import type { SearchCommand } from "@/components/search/SearchCommand";

export function SearchTrigger() {
  const trigger = useRef<HTMLButtonElement>(null);
  const returnFocus = useRef<HTMLElement | null>(null);
  const [Dialog, setDialog] = useState<typeof SearchCommand | null>(null);
  const [open, setOpen] = useState(false);
  const [failed, setFailed] = useState(false);
  const [shortcut, setShortcut] = useState("⌘K");

  useEffect(() => {
    if (!/Mac|iPhone|iPad|iPod/.test(navigator.platform || navigator.userAgent)) {
      setShortcut("Ctrl K");
    }
  }, []);

  useEffect(() => {
    if (!open || Dialog) return;
    let cancelled = false;
    import("@/components/search/SearchCommand").then(
      ({ SearchCommand }) => {
        if (!cancelled) setDialog(() => SearchCommand);
      },
      () => {
        if (!cancelled) {
          setFailed(true);
          setOpen(false);
        }
      },
    );
    return () => {
      cancelled = true;
    };
  }, [Dialog, open]);

  const changeOpen = useCallback((next: boolean, source?: HTMLElement) => {
    if (next) {
      const active = source ?? document.activeElement;
      returnFocus.current = active instanceof HTMLElement && active !== document.body
        ? active
        : trigger.current;
    } else {
      const target = returnFocus.current;
      requestAnimationFrame(() => {
        if (target?.isConnected) {
          target.focus({ preventScroll: true });
          if (document.activeElement === target) return;
        }
        trigger.current?.focus({ preventScroll: true });
      });
    }
    setOpen(next);
    setFailed(false);
  }, []);

  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if (event.key.toLowerCase() === "k" && (event.metaKey || event.ctrlKey)) {
        event.preventDefault();
        if (!event.repeat) changeOpen(!open);
      } else if (open && !Dialog && event.key === "Escape") {
        changeOpen(false);
      }
    }
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [Dialog, changeOpen, open]);

  return (
    <>
      <button
        ref={trigger}
        type="button"
        onClick={(event) => changeOpen(true, event.currentTarget)}
        className="inline-flex items-center gap-2 rounded-md border border-border bg-card px-3 py-1.5 text-sm text-muted-foreground outline-none transition-colors hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-4"
        aria-label="Search documentation"
        aria-haspopup="dialog"
      >
        <Search className="h-4 w-4 text-coral" />
        <span className="hidden sm:inline">Search docs</span>
        <kbd className="ml-1 hidden rounded border border-border bg-secondary px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground sm:inline">
          {shortcut}
        </kbd>
      </button>
      {open && !Dialog && (
        <span role="status" className="sr-only">Loading documentation search</span>
      )}
      {failed && (
        <p role="alert" className="absolute right-4 top-full rounded-md border border-border bg-card p-3 text-sm shadow-md">
          Search couldn&apos;t load. Reload the page to try again.
        </p>
      )}
      {open && Dialog && <Dialog onClose={() => changeOpen(false)} />}
    </>
  );
}
