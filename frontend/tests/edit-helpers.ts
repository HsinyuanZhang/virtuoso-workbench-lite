import type { APIRequestContext } from "@playwright/test";

export async function clearDemoEdit(request: APIRequestContext): Promise<void> {
  const path = "/api/edits/examples/Differential%20pair";
  const current = await (await request.get(path)).json() as { edit: unknown; revision: number };
  if (current.edit) {
    const response = await request.delete(`${path}?revision=${current.revision}`, { headers: { Origin: "http://127.0.0.1:8877" } });
    if (!response.ok()) throw new Error(`Cannot clear test edit: ${response.status()}`);
  }
}
