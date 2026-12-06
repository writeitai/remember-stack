"use client";

import { useId, useRef, useState, type KeyboardEvent, type ReactNode } from "react";

export type TabPanel = { label: string; content: ReactNode };

export function TabsClient({ tabs }: { tabs: TabPanel[] }) {
  const [active, setActive] = useState(0);
  return <TabStrip label="Deployment" tabs={tabs} active={active} onSelect={setActive} />;
}

/** All panels stay in the HTML for search and agent readers. */
export function TabStrip({
  label,
  tabs,
  active,
  onSelect,
}: {
  label: string;
  tabs: TabPanel[];
  active: number;
  onSelect: (index: number) => void;
}) {
  const id = useId();
  const buttons = useRef<Array<HTMLButtonElement | null>>([]);

  function select(index: number) {
    onSelect(index);
    // A client change can resize code panels above this control.
    requestAnimationFrame(() => {
      buttons.current[index]?.scrollIntoView({ block: "nearest", inline: "nearest" });
    });
  }

  function onKeyDown(event: KeyboardEvent, index: number) {
    let next;
    switch (event.key) {
      case "ArrowLeft":
        next = (index + tabs.length - 1) % tabs.length;
        break;
      case "ArrowRight":
        next = (index + 1) % tabs.length;
        break;
      case "Home":
        next = 0;
        break;
      case "End":
        next = tabs.length - 1;
        break;
      default:
        return;
    }
    event.preventDefault();
    select(next);
    buttons.current[next]?.focus({ preventScroll: true });
  }

  return (
    <div className="my-6 rounded-lg border border-border">
      <div role="tablist" aria-label={label} className="not-prose flex flex-wrap gap-1 border-b border-border px-2 pt-2">
        {tabs.map((tab, index) => (
          <button
            key={tab.label}
            ref={(button) => { buttons.current[index] = button; }}
            id={`${id}-tab-${index}`}
            type="button"
            role="tab"
            aria-controls={`${id}-panel-${index}`}
            aria-selected={index === active}
            tabIndex={index === active ? 0 : -1}
            onClick={() => select(index)}
            onKeyDown={(event) => onKeyDown(event, index)}
            className={
              index === active
                ? "rounded-t-md border-b-2 border-brand px-2 py-1.5 text-sm font-medium text-foreground sm:px-3"
                : "rounded-t-md px-2 py-1.5 text-sm text-muted-foreground hover:text-foreground sm:px-3"
            }
          >
            {tab.label}
          </button>
        ))}
      </div>
      {tabs.map((tab, index) => (
        <div
          key={tab.label}
          id={`${id}-panel-${index}`}
          role="tabpanel"
          aria-labelledby={`${id}-tab-${index}`}
          tabIndex={0}
          hidden={index !== active}
          className="px-5 [&>*:first-child]:mt-4"
        >
          {tab.content}
        </div>
      ))}
    </div>
  );
}
