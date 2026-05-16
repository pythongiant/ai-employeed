import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "AI Employees — Margin Bleed",
  description: "Findings from the autonomous margin-bleed agent.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body className="min-h-screen">{children}</body>
    </html>
  );
}
