import { afterEach, beforeEach, expect, vi } from "vitest";

export const http = vi.fn<typeof fetch>();
export const json = (data: unknown, status = 200) => Response.json(data, { status });

// Simula um transporte que pode responder mesmo após o cancelamento da rota.
export function pendingRequest() {
  let respond!: (response: Response) => void;
  http.mockReturnValueOnce(new Promise<Response>(resolve => { respond = resolve; }));
  return async (response: Response) => {
    respond(response);
    // Os listeners assíncronos do DOM não devolvem sua Promise a click/change.
    await new Promise(resolve => setTimeout(resolve, 0));
  };
}

export function el<T extends HTMLElement = HTMLElement>(selector: string): T {
  const node = document.querySelector<T>(selector);
  if (!node) throw new Error(`Elemento ausente: ${selector}`);
  return node;
}

export function expectRequest(index: number, method: string, path: string, body?: unknown) {
  const [url, init] = http.mock.calls[index]!;
  expect(url).toBe(path);
  expect(init?.method).toBe(method);
  expect(init?.body ? JSON.parse(String(init.body)) : undefined).toEqual(body);
}

beforeEach(() => {
  document.body.replaceChildren(document.createElement("main"));
  vi.stubGlobal("fetch", http.mockReset());
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  document.body.replaceChildren();
});
