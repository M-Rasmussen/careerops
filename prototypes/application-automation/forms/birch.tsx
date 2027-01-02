// A fictional application form in React: controlled inputs, react-select, an upload hidden behind a button, and a
// confirmation without a page load. Posting 2002 has an upload widget that ignores script-made events.
import { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import Select from "react-select";

const posting = location.pathname.split("/").pop()!;
const strict = posting === "2002";
const VETERAN = ["I am not a protected veteran", "I identify as one or more of the classifications of protected veteran", "I don't wish to answer"]
  .map((label) => ({ value: label, label }));

function Question({ label, error, children }: { label: string; error?: string; children: React.ReactNode }) {
  return <div data-question style={{ margin: "1rem 0" }}><div data-label id={label}>{label}</div>{children}{error && <p role="alert">{error}</p>}</div>;
}

function App() {
  const [loaded, setLoaded] = useState(false);
  const [v, setV] = useState({ name: "", email: "", location: "", linkedin: "", why: "", veteran: "" });
  const [file, setFile] = useState<{ name: string; token: string } | null>(null);
  const [uploading, setUploading] = useState(false);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [reference, setReference] = useState("");
  useEffect(() => { const t = setTimeout(() => setLoaded(true), 600); return () => clearTimeout(t); }, []); // drawn late
  if (reference) return <div data-confirmed><h2>Your application was sent</h2><p data-reference>{reference}</p></div>;
  if (!loaded) return <p>Loading…</p>;
  const text = (key: "name" | "email" | "location" | "linkedin", label: string, type = "text") => <Question label={label} error={errors[key]}>
    <input type={type} aria-labelledby={label} value={v[key]} onChange={(e) => setV({ ...v, [key]: e.target.value })} /></Question>;
  async function upload(e: React.ChangeEvent<HTMLInputElement>) {
    const chosen = e.target.files?.[0];
    if (!chosen || (strict && !e.nativeEvent.isTrusted)) return;
    setUploading(true);
    const body = new FormData();
    body.append("resume", chosen);
    const { token } = await (await fetch("/upload", { method: "POST", body })).json();
    setFile({ name: chosen.name, token });
    setUploading(false);
  }
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    const found: Record<string, string> = {};
    if (!v.name) found.name = "Enter your name";
    if (!v.email.includes("@")) found.email = "Enter a valid email";
    if (!file) found.resume = "Attach a résumé";
    setErrors(found);
    if (Object.keys(found).length) return;
    const answer = await fetch(location.pathname, { method: "POST", body: JSON.stringify({ ...v, resume: file!.token }) });
    setReference((await answer.json()).reference);
  }
  return <>
    <header><strong>Birchwood Labs</strong><h2>{strict ? "Strict Upload Engineer" : "Platform Engineer"}</h2></header>
    <form onSubmit={submit} noValidate>
      <Question label="Resume *" error={errors.resume}>
        <button type="button" onClick={() => document.getElementById("file")!.click()}>Attach</button>
        <input id="file" type="file" hidden onChange={upload} /> {uploading && <em data-uploading>Uploading…</em>}{file && <span>{file.name}</span>}
      </Question>
      {text("name", "Full name *")}{text("email", "Email *", "email")}{text("location", "Location")}{text("linkedin", "LinkedIn profile")}
      <Question label="Veteran status">
        <Select classNamePrefix="rs" options={VETERAN} aria-labelledby="Veteran status" value={VETERAN.find((o) => o.value === v.veteran) ?? null}
          onChange={(o) => setV({ ...v, veteran: o?.value ?? "" })} />
      </Question>
      <Question label="Why do you want to work here?">
        <textarea aria-labelledby="Why" maxLength={500} value={v.why} onChange={(e) => setV({ ...v, why: e.target.value })} />
      </Question>
      <button type="submit">Submit application</button>
    </form>
  </>;
}
createRoot(document.getElementById("root")!).render(<App />);
