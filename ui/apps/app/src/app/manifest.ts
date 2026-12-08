import type { MetadataRoute } from "next";

/** Lets the app be installed to a phone's home screen and open full screen. */
export default function manifest(): MetadataRoute.Manifest {
  return {
    name: "Ops Agent",
    short_name: "Ops Agent",
    description: "Ops Agent knowledge and platform assistant.",
    start_url: "/",
    display: "standalone",
    background_color: "#08090d",
    theme_color: "#08090d",
    icons: [
      { src: "/icons/icon-192.png", sizes: "192x192", type: "image/png" },
      { src: "/icons/icon-512.png", sizes: "512x512", type: "image/png" },
      { src: "/icons/maskable-512.png", sizes: "512x512", type: "image/png", purpose: "maskable" },
    ],
  };
}
