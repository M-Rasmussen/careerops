import { Component, type ReactNode } from "react";

/** Contains a render error to the part of the page that failed (with Try again) instead of blanking the whole app.
 * `resetKey`: a change (another page, another draft) clears the error. */
export class ErrorBoundary extends Component<{ children: ReactNode; label: string; resetKey?: unknown },
  { error: Error | null; key: unknown }> {
  state = { error: null as Error | null, key: this.props.resetKey };

  static getDerivedStateFromError(error: Error) { return { error }; }

  static getDerivedStateFromProps(props: { resetKey?: unknown }, state: { error: Error | null; key: unknown }) {
    return props.resetKey !== state.key ? { error: null, key: props.resetKey } : null;
  }

  componentDidCatch(error: Error) { console.error(`${this.props.label} failed to display`, error); }

  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div className="error" role="alert">
        <span>{this.props.label} couldn't be displayed ({this.state.error.message}). Nothing was changed or lost.</span>{" "}
        <button type="button" className="btn btn-small" onClick={() => this.setState({ error: null })}>Try again</button>
      </div>
    );
  }
}
