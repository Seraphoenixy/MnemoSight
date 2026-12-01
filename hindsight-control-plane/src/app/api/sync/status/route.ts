import { fetchDataplane } from "@/lib/dataplane-fetch";
import { NextResponse } from "next/server";
import { DATAPLANE_URL } from "@/lib/hindsight-client";

export async function GET() {
  const response = await fetchDataplane(`${DATAPLANE_URL}/v1/default/sync/status`, {
    method: "GET",
    cache: "no-store",
  });
  const data = await response.json().catch(() => ({ error: "Failed to read sync status" }));
  return NextResponse.json(data, { status: response.status });
}
