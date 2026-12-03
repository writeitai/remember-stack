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

function notifySubscribers() {
  for (const listener of subscribers) listener();
}

function onStorage(event: StorageEvent) {
  if (event.key !== storageKey && event.key !== null) return;
  preference = undefined;
  notifySubscribers();
}

function subscribe(listener: () => void) {
  if (!subscribers.size) window.addEventListener("storage", onStorage);
  subscribers.add(listener);
  return () => {
    subscribers.delete(listener);
    if (!subscribers.size) window.removeEventListener("storage", onStorage);
  };
}

function selectClient(client: ClientId) {
  try {
    window.localStorage.setItem(storageKey, client);
    preference = undefined;
  } catch {
    preference = client;
  }
  notifySubscribers();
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
