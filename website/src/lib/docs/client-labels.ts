export const clientLabels = {
  cli: "CLI",
  python: "Python SDK",
  typescript: "TypeScript SDK",
  curl: "curl",
} as const;

export type ClientId = keyof typeof clientLabels;
