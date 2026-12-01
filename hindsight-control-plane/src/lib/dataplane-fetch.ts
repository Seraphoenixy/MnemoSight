import { getDataplaneHeaders } from "@/lib/hindsight-client";

type DataplaneRequestInit = Omit<RequestInit, "headers"> & {
  headers?: Record<string, string>;
};

export function fetchDataplane(
  url: string | URL,
  init: DataplaneRequestInit = {}
): Promise<Response> {
  return fetch(url, { ...init, headers: getDataplaneHeaders(init.headers) });
}
