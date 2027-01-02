// What differs between application platforms; everything else is shared. Fictional platforms only.
export interface Platform {
  form: string;
  question: string; // the container of one question
  label: string; // the question's text inside it
  employer: string;
  position: string;
  submit: string;
  next?: string;
  step?: string;
  busy?: string; // shown while the site reads an uploaded résumé
  error: string;
  confirmation: string;
  reference: string;
  chosen?: string; // a searchable dropdown's current choice, when it isn't in its text box
}

export const PLATFORMS: Record<string, Platform> = {
  acorn: {
    form: "#application", question: ".field", label: "legend, label", employer: "[data-company]", position: "h1",
    submit: "#submit", busy: "[aria-busy=true]", error: ".error:not(:empty)", confirmation: "#thanks", reference: "#reference",
  },
  birch: {
    form: "form", question: "[data-question]", label: "[data-label]", employer: "header strong", position: "header h2",
    submit: "button[type=submit]", busy: "[data-uploading]", error: "[role=alert]", confirmation: "[data-confirmed]",
    reference: "[data-reference]", chosen: ".rs__single-value",
  },
  cedar: {
    form: "form", question: ".q", label: "legend, label", employer: ".org", position: ".role",
    submit: "button[name=finish]", next: "button[name=next]", step: "[aria-current=step]", error: ".problem",
    confirmation: ".done", reference: ".done code",
  },
};
