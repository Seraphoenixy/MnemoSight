import { fetchDataplane } from "@/lib/dataplane-fetch";
import { NextRequest, NextResponse } from "next/server";
import { dataplaneBankUrl, sdk, lowLevelClient } from "@/lib/hindsight-client";
import { respondWithSdk } from "@/lib/sdk-response";

export async function GET(
  request: NextRequest,
  { params }: { params: Promise<{ agentId: string }> }
) {
  const { agentId } = await params;
  const searchParams = request.nextUrl.searchParams;
  const status = searchParams.get("status") || undefined;
  const type = searchParams.get("type") || undefined;
  const limit = searchParams.get("limit") ? parseInt(searchParams.get("limit")!) : undefined;
  const offset = searchParams.get("offset") ? parseInt(searchParams.get("offset")!) : undefined;
  const excludeParents = searchParams.get("exclude_parents") === "true" ? true : undefined;

  const response = await sdk.listOperations({
    client: lowLevelClient,
    path: { bank_id: agentId },
    query: { status, type, limit, offset, exclude_parents: excludeParents },
  });
  return respondWithSdk(response, "Failed to fetch operations", { request });
}

export async function DELETE(
  request: NextRequest,
  { params }: { params: Promise<{ agentId: string }> }
) {
  const { agentId } = await params;
  const searchParams = request.nextUrl.searchParams;
  const operationId = searchParams.get("operation_id");

  if (!operationId) {
    const before = searchParams.get("before");
    const suffix = before ? `/operations?before=${encodeURIComponent(before)}` : "/operations";
    const res = await fetchDataplane(dataplaneBankUrl(agentId, suffix), {
      method: "DELETE",
    });
    const data = await res.json().catch(() => ({ error: "Failed to clear operations" }));
    return NextResponse.json(data, { status: res.status });
  }

  const response = await sdk.cancelOperation({
    client: lowLevelClient,
    path: { bank_id: agentId, operation_id: operationId },
  });
  return respondWithSdk(response, "Failed to cancel operation", { request });
}
