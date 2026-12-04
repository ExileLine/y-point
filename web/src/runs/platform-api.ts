import { request } from "../api";

export type PlatformWindow = "24h" | "7d";
export const platformWindows = [
  { value: "24h", label: "最近 24 小时" },
  { value: "7d", label: "最近 7 天" },
];

export type PlatformRunPage = {
  window_started_at: string;
  window_ended_at: string;
  through: number;
  size: number;
  page: number;
  total: number;
  totals: { runs: number; successes: number; eligible: number; reported_tokens: number | null };
  items: { id: string; state: string; create_time: string; owned: boolean }[];
};

export function listPlatformRuns(window: PlatformWindow, size: number, page = 1, state?: string, through?: number) {
  const query = new URLSearchParams({ window, size: String(size), page: String(page) });
  if (state) query.set("state", state);
  if (through) query.set("through", String(through));
  return request<PlatformRunPage>("/runs/platform?" + query);
}
