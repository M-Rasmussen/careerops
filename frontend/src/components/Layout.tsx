import { NavLink, Outlet, useLocation } from "react-router";
import { ErrorBoundary } from "./ErrorBoundary";
import { useData } from "../api/context";

// Simple line icons (24×24, stroke = currentColor); decorative, the link text names each page.
const ICONS: Record<string, string> = {
  dashboard: "M4 4h7v7H4zM13 4h7v4h-7zM13 10h7v10h-7zM4 13h7v7H4z",
  discover: "M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM20 20l-4-4",
  saved: "M6 3h12v18l-6-4-6 4z",
  applications: "M4 6h16v12H4zM4 7l8 6 8-6",
  documents: "M7 3h7l5 5v13H7zM14 3v5h5M10 13h6M10 17h6",
  profile: "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM4 21c0-4 4-6 8-6s8 2 8 6",
  settings: "M4 6h10M18 6h2M4 12h4M12 12h8M4 18h12M20 18h0M14 4v4M8 10v4M16 16v4",
  mail: "M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8zM16 12v1.5a2.5 2.5 0 0 0 5 0V12a9 9 0 1 0-4 7.5",
};

function Icon({ name }: { name: string }) {
  return (
    <svg className="nav-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <path d={ICONS[name]} fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

const GROUPS: { label: string; links: { to: string; label: string; icon: string; also?: string[] }[] }[] = [
  {
    label: "Job Search",
    links: [
      { to: "/", label: "Dashboard", icon: "dashboard" },
      // The Company Directory ("Manage sources") belongs to job discovery.
      { to: "/discovery", label: "Discover jobs", icon: "discover", also: ["/companies"] },
      { to: "/jobs", label: "Saved jobs", icon: "saved" },
      { to: "/applications", label: "Applications", icon: "applications" },
    ],
  },
  {
    label: "Career Resources",
    links: [
      { to: "/documents", label: "Documents", icon: "documents" },
      { to: "/profile", label: "My profile", icon: "profile" },
      { to: "/settings/ai", label: "AI settings", icon: "settings" },
      { to: "/settings/gmail", label: "Gmail", icon: "mail" },
    ],
  },
];

export function Layout() {
  const data = useData();
  const location = useLocation();

  function resetDemo() {
    if (!window.confirm("Reset the demo? All your changes will be replaced with the original sample data.")) return;
    data.reset?.();
    window.location.reload();
  }

  return (
    <div className="shell">
      <a className="skip-link" href="#main">Skip to content</a>
      <aside className="sidebar">
        <div className="brand">CareerOps</div>
        <nav aria-label="Main">
          {GROUPS.map((g) => (
            <div key={g.label} className="nav-group" role="group" aria-labelledby={`nav-${g.label.replace(" ", "-")}`}>
              <p className="nav-group-label" id={`nav-${g.label.replace(" ", "-")}`}>{g.label}</p>
              {g.links.map((l) => {
                const alsoActive = l.also?.some((p) => location.pathname.startsWith(p));
                return (
                  <NavLink key={l.to} to={l.to} end={l.to === "/"}
                    className={({ isActive }) => (isActive || alsoActive ? "active" : undefined)}>
                    <Icon name={l.icon} /><span>{l.label}</span>
                  </NavLink>
                );
              })}
            </div>
          ))}
        </nav>
        {data.mode === "demo" && (
          <button type="button" className="btn btn-small sidebar-reset" onClick={resetDemo}>Reset demo</button>
        )}
      </aside>
      <div className="content">
        {data.mode === "demo" && (
          <div className="demo-banner" role="note">
            <strong>Demo mode</strong> — fictional sample data stored only in your browser. No real backend, database, or personal data.
          </div>
        )}
        <main id="main" tabIndex={-1}>
          <ErrorBoundary label="This page" resetKey={location.pathname}><Outlet /></ErrorBoundary>
        </main>
      </div>
    </div>
  );
}
