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
    const q = searchParams.get("q");
    const source = searchParams.get("source");
    const limit = searchParams.get("limit");
    const offset = searchParams.get("offset");

    const queryParams = new URLSearchParams();
    if (q) queryParams.append("q", q);
    if (source) queryParams.append("source", source);
    if (limit) queryParams.append("limit", limit);
    if (offset) queryParams.append("offset", offset);

    const url = dataplaneBankUrl(bankId, `/tags${queryParams.toString() ? `?${queryParams}` : ""}`);
    const response = await fetchDataplane(url, { method: "GET" });

    if (!response.ok) {
      const errorText = await response.text();
      console.error("API error listing tags:", errorText);
      return NextResponse.json(
        localizeApiErrorPayload(request, {
          error: "Failed to list tags",
          errorKey: "api.errors.tags.list",
        }),
        { status: response.status }
      );
    }

    const data = await response.json();
    return NextResponse.json(data, { status: 200 });
  } catch (error) {
    console.error("Error listing tags:", error);
    return NextResponse.json(
      localizeApiErrorPayload(request, {
        error: "Failed to list tags",
        errorKey: "api.errors.tags.list",
      }),
      { status: 500 }
    );
  }
}
