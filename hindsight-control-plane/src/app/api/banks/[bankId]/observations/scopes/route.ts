import { fetchDataplane } from "@/lib/dataplane-fetch";
import { NextResponse } from "next/server";
import { localizeApiErrorPayload, missingQueryParam } from "@/lib/i18n/api-errors";
import { DATAPLANE_URL } from "@/lib/hindsight-client";

export async function GET(request: Request, { params }: { params: Promise<{ bankId: string }> }) {
  try {
    const { bankId } = await params;

    if (!bankId) {
      return missingQueryParam(request, "bank_id");
    }

    const { searchParams } = new URL(request.url);
    const queryParams = new URLSearchParams();
    for (const key of ["limit", "offset"]) {
      const value = searchParams.get(key);
      if (value) queryParams.append(key, value);
    }

    const response = await fetchDataplane(
      `${DATAPLANE_URL}/v1/default/banks/${bankId}/observations/scopes${queryParams.toString() ? `?${queryParams}` : ""}`
    );

    if (!response.ok) {
      const error = await response.json().catch(() => ({ detail: response.statusText }));
      return NextResponse.json(error, { status: response.status });
    }

    const data = await response.json();
    return NextResponse.json(data, { status: 200 });
  } catch (error) {
    console.error("Error listing observation scopes:", error);
    return NextResponse.json(
      localizeApiErrorPayload(request, {
        error: "Failed to list observation scopes",
        errorKey: "api.errors.observations.list",
      }),
      { status: 500 }
    );
  }
}
