import type { ImgHTMLAttributes } from "react";
import { withBasePath } from "@/lib/base-path";

export default function Image({
  alt,
  src,
  fill,
  style,
  ...attributes
}: ImgHTMLAttributes<HTMLImageElement> & { alt: string; fill?: boolean; unoptimized?: boolean }) {
  delete attributes.unoptimized;
  const resolvedSrc = typeof src === "string" && src.startsWith("/") ? withBasePath(src) : src;
  const imageStyle = fill
    ? { position: "absolute" as const, inset: 0, width: "100%", height: "100%", ...style }
    : style;
  return <img {...attributes} alt={alt} src={resolvedSrc} style={imageStyle} />;
}
