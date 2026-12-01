import { fetchDataplane } from "@/lib/dataplane-fetch";
import { NextRequest, NextResponse } from "next/server";
import { localizeApiErrorPayload, missingQueryParam } from "@/lib/i18n/api-errors";
import { dataplaneBankUrl } from "@/lib/hindsight-client";

function bankId(request: NextRequest): string | null {
  return request.nextUrl.searchParams.get("bank_id");
}

export async function PATCH(
  request: NextRequest,
  { params }: { params: Promise<{ nodeId: string }> }
) {
  try {
    const { nodeId } = await params;
    const bank = bankId(request);
    if (!bank) {
      return missingQueryParam(request, "bank_id");
    }
    const body = await request.json();
    const response = await fetchDataplane(
      dataplaneBankUrl(bank, `/pages/nodes/${encodeURIComponent(decodeURIComponent(nodeId))}`),
      {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      }
    );
    if (!response.ok) {
      const error = await response.json().catch(() => ({ detail: response.statusText }));
      return NextResponse.json(error, { status: response.status });
    }
    return NextResponse.json(await response.json(), { status: 200 });
  } catch (error) {
    console.error("Failed to update node:", error);
    return NextResponse.json(
      localizeApiErrorPayload(request, {
        error: "Failed to update node",
        errorKey: "api.errors.pages.updateNode",
      }),
      { status: 500 }
    );
  }
}

export async function DELETE(
  request: NextRequest,
  { params }: { params: Promise<{ nodeId: string }> }
) {
  try {
    const { nodeId } = await params;
    const bank = bankId(request);
    if (!bank) {
      return missingQueryParam(request, "bank_id");
    }
    const response = await fetchDataplane(
      dataplaneBankUrl(bank, `/pages/nodes/${encodeURIComponent(decodeURIComponent(nodeId))}`),
      { method: "DELETE" }
    );
    if (!response.ok) {
      const error = await response.json().catch(() => ({ detail: response.statusText }));
      return NextResponse.json(error, { status: response.status });
    }
    return NextResponse.json(await response.json(), { status: 200 });
  } catch (error) {
    console.error("Failed to delete node:", error);
    return NextResponse.json(
      localizeApiErrorPayload(request, {
        error: "Failed to delete node",
        errorKey: "api.errors.pages.deleteNode",
      }),
      { status: 500 }
    );
  }
}
