import { NextRequest, NextResponse } from "next/server";
import { dataplaneBankUrl, getDataplaneHeaders } from "@/lib/hindsight-client";

export async function GET(
  request: NextRequest,
  { params }: { params: Promise<{ bankId: string }> }
) {
  const { bankId } = await params;
  const limit = request.nextUrl.searchParams.get("limit") || "20";
  const res = await fetch(
    dataplaneBankUrl(bankId, `/dream/runs?limit=${encodeURIComponent(limit)}`),
    {
      headers: getDataplaneHeaders(),
    }
  );
  const data = await res.json().catch(() => ({ error: "Invalid response" }));
  return NextResponse.json(data, { status: res.status });
}
