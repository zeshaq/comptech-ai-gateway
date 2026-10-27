import { cx } from "@/lib/cva.config";
import { UiLoadingSpinner } from "../ui/ui-loading-spinner";
// CompTech logo (white on transparent, outlined text). Bundled locally for air-gapped installs.
// To change the logo, replace public/assets/logos/comptech-loader-logo.svg (keep the filename) and rebuild.
import loaderLogo from "../../../public/assets/logos/comptech-loader-logo.svg";

export default function LoadingScreen() {
  return (
    <div className={cx("h-screen", "flex flex-col items-center justify-center gap-6")} style={{ backgroundColor: "#0C0C1E" }}>
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img src={loaderLogo.src ?? loaderLogo} alt="Comptech AI Gateway" className="h-12 w-auto" />
      <div className="flex items-center justify-center gap-2">
        <UiLoadingSpinner className="size-4 text-[#01DA8C]" />
        <span className="text-sm text-gray-300">Loading...</span>
      </div>
    </div>
  );
}
