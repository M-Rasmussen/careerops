// Draws each page of a PDF (the exact bytes the download uses) as a white sheet, so the preview has no viewer chrome.
// pdf.js is loaded only when a preview is shown; if it can't run (old browser, tests), the PDF opens in the browser's viewer.
import { useEffect, useRef, useState } from "react";

export function PdfPages({ url, label }: { url: string; label: string }) {
  const box = useRef<HTMLDivElement>(null);
  const [failed, setFailed] = useState(false);
  const [width, setWidth] = useState(0);

  useEffect(() => { // re-render at the new width when the layout changes (sidebar, window size)
    const el = box.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(([e]) => setWidth(Math.round(e.contentRect.width)));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  useEffect(() => {
    const el = box.current;
    if (!el || width === 0) return;
    let cancelled = false;
    (async () => {
      const pdfjs = await import("pdfjs-dist");
      pdfjs.GlobalWorkerOptions.workerSrc = (await import("pdfjs-dist/build/pdf.worker.min.mjs?url")).default;
      const doc = await pdfjs.getDocument(url).promise;
      const canvases: HTMLCanvasElement[] = [];
      for (let n = 1; n <= doc.numPages; n++) {
        const page = await doc.getPage(n);
        const scale = width / page.getViewport({ scale: 1 }).width;
        const ratio = window.devicePixelRatio || 1;
        const vp = page.getViewport({ scale: scale * ratio });
        const canvas = document.createElement("canvas");
        canvas.width = Math.floor(vp.width);
        canvas.height = Math.floor(vp.height);
        canvas.className = "pdf-page";
        canvas.setAttribute("aria-label", `Page ${n} of ${doc.numPages}`);
        await page.render({ canvas, viewport: vp }).promise;
        canvases.push(canvas);
      }
      void doc.destroy();
      if (!cancelled) el.replaceChildren(...canvases);
    })().catch(() => { if (!cancelled) setFailed(true); });
    return () => { cancelled = true; };
  }, [url, width]);

  if (failed) return <iframe className="resume-preview" title={label} src={`${url}#navpanes=0&view=FitH`} />;
  return <div ref={box} className="pdf-pages" role="document" aria-label={label} data-src={url} />;
}
