import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "异界来信",
  description: "创造一个异世界，和生活在那里的笔友通信。",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return <html lang="zh-CN"><body>{children}</body></html>;
}
