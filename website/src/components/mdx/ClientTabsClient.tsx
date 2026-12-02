"use client";

import { useSyncExternalStore } from "react";
import { TabStrip, type TabPanel } from "@/components/mdx/TabsClient";
import { clientLabels, type ClientId } from "@/lib/docs/client-labels";

const storageKey = "remember-docs-client";
const subscribers = new Set<() => void>();
let preference: ClientId | undefined;

function getPreference(): ClientId {
  if (preference) return preference;
  try {
    const stored = window.localStorage.getItem(storageKey);
    if (stored && Object.hasOwn(clientLabels, stored)) return stored as ClientId;
  } catch {
    // Storage can be blocked. Selection still works for the current page.
  }
  return "cli";
}

function subscribe(listener: () => void) {
  subscribers.add(listener);
  return () => { subscribers.delete(listener); };
}

function selectClient(client: ClientId) {
  preference = client;
  try {
    window.localStorage.setItem(storageKey, client);
  } catch {
    // The preference remains available for client-side navigation.
  }
  for (const listener of subscribers) listener();
}

const defaultClient = (): ClientId => "cli";

export function ClientTabsClient({ tabs }: { tabs: (TabPanel & { client: ClientId })[] }) {
  const client = useSyncExternalStore(subscribe, getPreference, defaultClient);
  const active = Math.max(0, tabs.findIndex((tab) => tab.client === client));
  return (
    <TabStrip
      label="Client"
      tabs={tabs}
      active={active}
      onSelect={(index) => selectClient(tabs[index].client)}
    />
  );
}
