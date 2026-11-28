"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";
import { api, type Health } from "@/lib/api";

const LINKS = [
  { href: "/", label: "Ask" },
  { href: "/approvals", label: "Approvals" },
  { href: "/audit", label: "Audit log" },
  { href: "/data", label: "Data" },
];

export function TopBar() {
  const path = usePathname();
  const [health, setHealth] = useState<Health | null>(null);
  const [pending, setPending] = useState(0);
  const [down, setDown] = useState(false);

  useEffect(() => {
    const load = () =>
      Promise.all([api.health(), api.pending()])
        .then(([h, p]) => {
          setHealth(h);
          setPending(p.length);
          setDown(false);
        })
        .catch(() => setDown(true));
    load();
    const t = setInterval(load, 5000);
    return () => clearInterval(t);
  }, [path]);

  return (
    <header className="top">
      <span className="logo">FinOps Copilot</span>
      <nav>
        {LINKS.map((l) => (
          <Link key={l.href} href={l.href} className={path === l.href ? "on" : ""}>
            {l.label}
            {l.href === "/approvals" && pending > 0 ? ` (${pending})` : ""}
          </Link>
        ))}
      </nav>
      <div className="status">
        {down && <span className="pill bad">API unreachable on :8000</span>}
        {health && (
          <>
            <span className={`pill ${health.model ? "brand" : "warn"}`} title={`composer: ${health.composer}`}>
              planner: {health.model ?? health.planner}
            </span>
            <span className="pill">sandbox: {health.sandbox}</span>
            <span className="pill">{health.documents} documents</span>
          </>
        )}
      </div>
    </header>
  );
}
