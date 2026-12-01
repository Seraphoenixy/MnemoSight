import { fetchDataplane } from "@/lib/dataplane-fetch";
import { NextRequest, NextResponse } from "next/server";
import { localizeApiErrorPayload, missingQueryParam } from "@/lib/i18n/api-errors";
import { dataplaneBankUrl } from "@/lib/hindsight-client";

export async function POST(request: NextRequest) {
  try {
    const bankId = request.nextUrl.searchParams.get("bank_id");
    if (!bankId) {
      return missingQueryParam(request, "bank_id");
    }
    const body = await request.json();
    const response = await fetchDataplane(dataplaneBankUrl(bankId, "/pages/folders"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!response.ok) {
      const error = await response.json().catch(() => ({ detail: response.statusText }));
      return NextResponse.json(error, { status: response.status });
    }
    return NextResponse.json(await response.json(), { status: response.status });
  } catch (error) {
    console.error("Failed to create folder:", error);
    return NextResponse.json(
      localizeApiErrorPayload(request, {
        error: "Failed to create folder",
        errorKey: "api.errors.pages.createFolder",
      }),
      { status: 500 }
    );
  }
}
