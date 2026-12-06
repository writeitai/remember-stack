"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { Command } from "cmdk";
import { FileText, Search } from "lucide-react";
import { searchDocs, sanitizeDocUrl, type SearchOutcome } from "@/lib/search/pagefind";

const EMPTY: SearchOutcome = { status: "empty", results: [] };

export function SearchCommand({
  onClose,
}: {
  onClose: () => void;
}) {
  const router = useRouter();
  const [query, setQuery] = useState("");
  const [outcome, setOutcome] = useState<SearchOutcome>(EMPTY);
  const [loading, setLoading] = useState(false);

  function updateQuery(value: string) {
    setQuery(value);
    setOutcome(EMPTY);
    setLoading(Boolean(value.trim()));
  }

  useEffect(() => {
    const term = query.trim();
    if (!term) return;
    let cancelled = false;
    const timer = setTimeout(() => {
      searchDocs(term).then((result) => {
        if (cancelled) return;
        setOutcome(result);
        setLoading(false);
      });
    }, 150);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [query]);

  function onSelect(url: string) {
    onClose();
    router.push(sanitizeDocUrl(url));
  }

  const { status, results } = outcome;

  return (
    <Command.Dialog
      open
      onOpenChange={(open) => { if (!open) onClose(); }}
      label="Search documentation"
      shouldFilter={false}
      loop
      overlayClassName="fixed inset-0 z-50 bg-black/50 backdrop-blur-sm"
      contentClassName="fixed left-1/2 top-[12%] z-50 w-[calc(100%-2rem)] max-w-xl -translate-x-1/2"
      className="overflow-hidden rounded-xl border border-border bg-popover text-popover-foreground shadow-2xl"
    >
      <div className="flex items-center gap-2 border-b border-border px-4">
        <Search className="h-4 w-4 shrink-0 text-muted-foreground" />
        <Command.Input
          value={query}
          onValueChange={updateQuery}
          placeholder="Search the docs..."
          className="h-12 w-full bg-transparent text-sm outline-none placeholder:text-muted-foreground"
        />
      </div>
      <Command.List className="max-h-[60vh] overflow-y-auto p-2">
        {loading && (
          <div className="px-3 py-6 text-center text-sm text-muted-foreground">
            Searching...
          </div>
        )}
        {!loading && status === "empty" && (
          <div className="px-3 py-6 text-center text-sm text-muted-foreground">
            Type to search the documentation.
          </div>
        )}
        {!loading && status === "ok" && results.length === 0 && (
          <Command.Empty className="px-3 py-6 text-center text-sm text-muted-foreground">
            No results found.
          </Command.Empty>
        )}
        {!loading && status === "unavailable" && (
          <div className="px-3 py-6 text-center text-sm text-muted-foreground">
            Search couldn&apos;t load. Reload the page to try again.
          </div>
        )}
        {!loading && status === "error" && (
          <div className="px-3 py-6 text-center text-sm text-muted-foreground">
            Something went wrong. Try a different search.
          </div>
        )}
        {results.map((result) => (
          <Command.Item
            key={result.url}
            value={result.url}
            onSelect={() => onSelect(result.url)}
            className="flex cursor-pointer flex-col gap-1 rounded-md px-3 py-2 text-sm data-[selected=true]:bg-brand-soft data-[selected=true]:text-accent-foreground"
          >
            <span className="flex items-center gap-2 font-medium">
              <FileText className="h-3.5 w-3.5 shrink-0 text-teal" />
              {result.title}
            </span>
            <span
              className="line-clamp-2 text-xs text-muted-foreground"
              dangerouslySetInnerHTML={{ __html: result.excerpt }}
            />
          </Command.Item>
        ))}
      </Command.List>
      <div className="flex items-center justify-end gap-2 border-t border-border px-4 py-2 text-[11px] text-muted-foreground">
        <span>
          <kbd className="rounded border border-border bg-secondary px-1 font-mono">
            ↵
          </kbd>{" "}
          to open
        </span>
        <span>
          <kbd className="rounded border border-border bg-secondary px-1 font-mono">
            esc
          </kbd>{" "}
          to close
        </span>
      </div>
    </Command.Dialog>
  );
}
