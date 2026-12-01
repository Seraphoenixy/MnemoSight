export function formatFileSize(bytes: number, kilobyteDigits = 1): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(kilobyteDigits)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}
