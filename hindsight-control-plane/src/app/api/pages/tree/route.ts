import { fetchDataplane } from "@/lib/dataplane-fetch";
import { NextRequest, NextResponse } from "next/server";
import { localizeApiErrorPayload, missingQueryParam } from "@/lib/i18n/api-errors";
import { dataplaneBankUrl } from "@/lib/hindsight-client";
import { appendTagFilter, readTagFilter } from "@/lib/tag-filter-params";

export async function GET(request: NextRequest) {
  try {
    const bankId = request.nextUrl.searchParams.get("bank_id");
    if (!bankId) {
      return missingQueryParam(request, "bank_id");
    }
    const query = new URLSearchParams();
    appendTagFilter(query, readTagFilter(request.nextUrl.searchParams));
    const response = await fetchDataplane(dataplaneBankUrl(bankId, `/pages/tree?${query}`));
    if (!response.ok) {
      const error = await response.json().catch(() => ({ detail: response.statusText }));
      return NextResponse.json(error, { status: response.status });
    }
    return NextResponse.json(await response.json(), { status: 200 });
  } catch (error) {
    console.error("Failed to fetch page tree:", error);
    return NextResponse.json(
      localizeApiErrorPayload(request, {
        error: "Failed to fetch page tree",
        errorKey: "api.errors.pages.tree",
      }),
      { status: 500 }
    );
  }
}
