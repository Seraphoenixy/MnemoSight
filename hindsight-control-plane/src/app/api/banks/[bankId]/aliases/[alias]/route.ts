import { fetchDataplane } from "@/lib/dataplane-fetch";
import { NextResponse } from "next/server";
import { localizeApiErrorPayload, missingQueryParam } from "@/lib/i18n/api-errors";
import { dataplaneBankUrl } from "@/lib/hindsight-client";

export async function PATCH(
  request: Request,
  { params }: { params: Promise<{ bankId: string; alias: string }> }
) {
  try {
    const { bankId, alias } = await params;

    if (!bankId) {
      return missingQueryParam(request, "bank_id");
    }

    const body = await request.json();

    const response = await fetchDataplane(
      dataplaneBankUrl(bankId, `/aliases/${encodeURIComponent(alias)}`),
      {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      }
    );

    if (!response.ok) {
      const errorText = await response.text();
      console.error("API error setting primary bank alias:", errorText);
      return NextResponse.json(
        localizeApiErrorPayload(request, {
          error: "Failed to update bank alias",
          errorKey: "api.errors.bankAliases.update",
        }),
        { status: response.status }
      );
    }

    const data = await response.json();
    return NextResponse.json(data, { status: 200 });
  } catch (error) {
    console.error("Error setting primary bank alias:", error);
    return NextResponse.json(
      localizeApiErrorPayload(request, {
        error: "Failed to update bank alias",
        errorKey: "api.errors.bankAliases.update",
      }),
      { status: 500 }
    );
  }
}

export async function DELETE(
  request: Request,
  { params }: { params: Promise<{ bankId: string; alias: string }> }
) {
  try {
    const { bankId, alias } = await params;

    if (!bankId) {
      return missingQueryParam(request, "bank_id");
    }

    const response = await fetchDataplane(
      dataplaneBankUrl(bankId, `/aliases/${encodeURIComponent(alias)}`),
      { method: "DELETE" }
    );

    if (!response.ok) {
      const errorText = await response.text();
      console.error("API error deleting bank alias:", errorText);
      return NextResponse.json(
        localizeApiErrorPayload(request, {
          error: "Failed to delete bank alias",
          errorKey: "api.errors.bankAliases.delete",
        }),
        { status: response.status }
      );
    }

    const data = await response.json();
    return NextResponse.json(data, { status: 200 });
  } catch (error) {
    console.error("Error deleting bank alias:", error);
    return NextResponse.json(
      localizeApiErrorPayload(request, {
        error: "Failed to delete bank alias",
        errorKey: "api.errors.bankAliases.delete",
      }),
      { status: 500 }
    );
  }
}
