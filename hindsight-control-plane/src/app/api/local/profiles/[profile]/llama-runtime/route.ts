import { localRoute } from "@/lib/local-route";
import { installLlamaRuntime } from "@/lib/ops";

export const dynamic = "force-dynamic";

export async function POST(
  request: Request,
  { params }: { params: Promise<{ profile: string }> }
): Promise<Response> {
  const { profile } = await params;
  return localRoute(request, () => installLlamaRuntime(profile));
}
