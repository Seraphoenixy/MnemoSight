import { fetchDataplane } from "@/lib/dataplane-fetch";
import { NextRequest, NextResponse } from "next/server";
import { dataplaneBankUrl } from "@/lib/hindsight-client";

export async function GET(
  request: NextRequest,
  { params }: { params: Promise<{ bankId: string }> }
) {
  const { bankId } = await params;
  const limit = request.nextUrl.searchParams.get("limit") || "20";
  const res = await fetchDataplane(
    dataplaneBankUrl(bankId, `/dream/runs?limit=${encodeURIComponent(limit)}`)
  );
  const data = await res.json().catch(() => ({ error: "Invalid response" }));
  return NextResponse.json(data, { status: res.status });
}
