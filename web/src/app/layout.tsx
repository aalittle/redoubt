import type { ReactNode } from "react";
import "@fontsource-variable/figtree";
import "./globals.css";

export const metadata = { title: "Redoubt" };

export default function Layout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
