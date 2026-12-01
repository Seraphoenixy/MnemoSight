import { fetchDataplane } from "@/lib/dataplane-fetch";
import { NextRequest, NextResponse } from "next/server";
import { dataplaneBankUrl } from "@/lib/hindsight-client";

export async function GET(
  request: NextRequest,
  { params }: { params: Promise<{ bankId: string }> }
) {
  const { bankId } = await params;
  const sp = request.nextUrl.searchParams;
  const qs = new URLSearchParams();
  if (sp.has("status")) qs.set("status", sp.get("status")!);
  if (sp.has("action_type")) qs.set("action_type", sp.get("action_type")!);
  if (sp.has("limit")) qs.set("limit", sp.get("limit")!);
  if (sp.has("offset")) qs.set("offset", sp.get("offset")!);
  const suffix = `/dream/proposals${qs.toString() ? `?${qs.toString()}` : ""}`;
  const res = await fetchDataplane(dataplaneBankUrl(bankId, suffix));
  const data = await res.json().catch(() => ({ error: "Invalid response" }));
  return NextResponse.json(data, { status: res.status });
}
