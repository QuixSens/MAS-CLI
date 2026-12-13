import { APP } from "../brand";

/** The mark: a sun going down behind a horizon - the afternoon show. `moving`: the loader (its bands sink one by one). */
export function Mark({ size = 26, moving }: { size?: number; moving?: boolean }) {
  return (
    <svg className={`mark ${moving ? "moving" : ""}`} width={size} height={size} viewBox="0 0 64 64" fill="currentColor" aria-hidden="true">
      <path d="M6 35.5a26 26 0 1 1 52 0z" />
      <path d="M7.2 40.5h49.6a26 26 0 0 1-3 7H10.2a26 26 0 0 1-3-7z" opacity=".66" />
      <path d="M14 52.5h36a26 26 0 0 1-7.6 5.9H21.6a26 26 0 0 1-7.6-5.9z" opacity=".34" />
    </svg>
  );
}

export function Brand() {
  return <><Mark /><span className="wordmark">{APP.toLowerCase()}</span></>;
}
