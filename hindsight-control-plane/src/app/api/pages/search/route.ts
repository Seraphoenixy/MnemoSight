import { fetchDataplane } from "@/lib/dataplane-fetch";
import { NextRequest, NextResponse } from "next/server";
import { localizeApiErrorPayload, missingQueryParam } from "@/lib/i18n/api-errors";
import { dataplaneBankUrl } from "@/lib/hindsight-client";
import { appendTagFilter, readTagFilter } from "@/lib/tag-filter-params";

export async function GET(request: NextRequest) {
  try {
    const bankId = request.nextUrl.searchParams.get("bank_id");
    const q = request.nextUrl.searchParams.get("q");
    const limit = request.nextUrl.searchParams.get("limit") ?? "10";
    if (!bankId) {
      return missingQueryParam(request, "bank_id");
    }
    if (!q || !q.trim()) {
      return NextResponse.json({ results: [], total: 0 }, { status: 200 });
    }
    const query = new URLSearchParams({ q, limit });
    appendTagFilter(query, readTagFilter(request.nextUrl.searchParams));
    const path = `/pages/search?${query}`;
    const response = await fetchDataplane(dataplaneBankUrl(bankId, path));
    if (!response.ok) {
      const error = await response.json().catch(() => ({ detail: response.statusText }));
      return NextResponse.json(error, { status: response.status });
    }
    return NextResponse.json(await response.json(), { status: 200 });
  } catch (error) {
    console.error("Failed to search pages:", error);
    return NextResponse.json(
      localizeApiErrorPayload(request, {
        error: "Failed to search pages",
        errorKey: "api.errors.pages.search",
      }),
      { status: 500 }
    );
  }
}
