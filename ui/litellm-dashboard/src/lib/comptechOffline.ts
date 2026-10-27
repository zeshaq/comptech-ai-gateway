/** Comptech AI Gateway: air-gapped UI. On by default; build with NEXT_PUBLIC_COMPTECH_OFFLINE=false to restore upstream behavior. */
export const COMPTECH_OFFLINE: boolean = process.env.NEXT_PUBLIC_COMPTECH_OFFLINE !== "false";
