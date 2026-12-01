import { fetchDataplane } from "@/lib/dataplane-fetch";
import { NextRequest, NextResponse } from "next/server";
import { dataplaneBankUrl } from "@/lib/hindsight-client";

export async function GET(
  _request: NextRequest,
  { params }: { params: Promise<{ bankId: string }> }
) {
  const { bankId } = await params;
  const res = await fetchDataplane(dataplaneBankUrl(bankId, "/skills?include_all=true"));
  const data = await res.json().catch(() => ({ error: "Invalid response" }));
  return NextResponse.json(data, { status: res.status });
}
