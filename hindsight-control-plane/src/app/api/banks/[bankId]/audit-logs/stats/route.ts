import { fetchDataplane } from "@/lib/dataplane-fetch";
import { NextResponse } from "next/server";
import { localizeApiErrorPayload, missingQueryParam } from "@/lib/i18n/api-errors";
import { dataplaneBankUrl } from "@/lib/hindsight-client";

export async function GET(request: Request, { params }: { params: Promise<{ bankId: string }> }) {
  try {
    const { bankId } = await params;
    if (!bankId) {
      return missingQueryParam(request, "bank_id");
    }

    const { searchParams } = new URL(request.url);
    const query = searchParams.toString();

    const url = dataplaneBankUrl(bankId, `/audit-logs/stats${query ? `?${query}` : ""}`);
    const response = await fetchDataplane(url, {
      method: "GET",
    });

    const data = await response.json();
    if (!response.ok) {
      return NextResponse.json(
        localizeApiErrorPayload(request, {
          error: data.detail || "Failed to get audit log stats",
          errorKey: "api.errors.auditLogs.stats",
        }),
        { status: response.status }
      );
    }

    return NextResponse.json(data, { status: 200 });
  } catch (error) {
    console.error("Error getting audit log stats:", error);
    return NextResponse.json(
      localizeApiErrorPayload(request, {
        error: "Failed to get audit log stats",
        errorKey: "api.errors.auditLogs.stats",
      }),
      { status: 500 }
    );
  }
}
