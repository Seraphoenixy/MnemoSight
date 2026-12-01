import { fetchDataplane } from "@/lib/dataplane-fetch";
import { NextRequest, NextResponse } from "next/server";
import { localizeApiErrorPayload, missingQueryParam } from "@/lib/i18n/api-errors";
import { dataplaneBankUrl } from "@/lib/hindsight-client";

export async function GET(
  request: NextRequest,
  { params }: { params: Promise<{ pageId: string }> }
) {
  try {
    const { pageId } = await params;
    const bankId = request.nextUrl.searchParams.get("bank_id");
    if (!bankId) {
      return missingQueryParam(request, "bank_id");
    }
    const response = await fetchDataplane(
      dataplaneBankUrl(bankId, `/pages/${encodeURIComponent(decodeURIComponent(pageId))}`)
    );
    if (!response.ok) {
      const error = await response.json().catch(() => ({ detail: response.statusText }));
      return NextResponse.json(error, { status: response.status });
    }
    return NextResponse.json(await response.json(), { status: 200 });
  } catch (error) {
    console.error("Failed to fetch page:", error);
    return NextResponse.json(
      localizeApiErrorPayload(request, {
        error: "Failed to fetch page",
        errorKey: "api.errors.pages.fetchPage",
      }),
      { status: 500 }
    );
  }
}
