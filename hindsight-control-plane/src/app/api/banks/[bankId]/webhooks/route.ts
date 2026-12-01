import { fetchDataplane } from "@/lib/dataplane-fetch";
import { NextResponse } from "next/server";
import { dataplaneBankUrl } from "@/lib/hindsight-client";
import { localizeApiErrorPayload } from "@/lib/i18n/api-errors";

export async function GET(request: Request, { params }: { params: Promise<{ bankId: string }> }) {
  const { bankId } = await params;
  const { searchParams } = new URL(request.url);
  const queryParams = new URLSearchParams();
  for (const key of ["limit", "offset"]) {
    const value = searchParams.get(key);
    if (value) queryParams.append(key, value);
  }
  const path = `/webhooks${queryParams.toString() ? `?${queryParams}` : ""}`;
  const res = await fetchDataplane(dataplaneBankUrl(bankId, path), {
    headers: { "Content-Type": "application/json" },
  });
  const data = await res.json();
  if (!res.ok)
    return NextResponse.json(
      localizeApiErrorPayload(request, {
        error: data.detail || "Failed to list webhooks",
        errorKey: "api.errors.webhooks.list",
      }),
      { status: res.status }
    );
  return NextResponse.json(data);
}

export async function POST(request: Request, { params }: { params: Promise<{ bankId: string }> }) {
  const { bankId } = await params;
  const body = await request.json();
  const res = await fetchDataplane(dataplaneBankUrl(bankId, "/webhooks"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await res.json();
  if (!res.ok)
    return NextResponse.json(
      localizeApiErrorPayload(request, {
        error: data.detail || "Failed to create webhook",
        errorKey: "api.errors.webhooks.create",
      }),
      { status: res.status }
    );
  return NextResponse.json(data, { status: 201 });
}
