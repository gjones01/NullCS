import type { Metadata } from "next";
import { Download, ArrowUpRight } from "lucide-react";
import Image from "next/image";
import { desktopReleaseUrl } from "@/lib/desktop-release";
import publishedRelease from "@/lib/published-desktop-release.json";

export const metadata: Metadata = { title: "Download NullCS" };

const reportCapture = "/assets/observatory/desktop-results-beta5.png";

export default function AnalyzePage() {
  const download = desktopReleaseUrl(process.env.NULLCS_DESKTOP_DOWNLOAD_URL ?? publishedRelease.downloadUrl);
  return (
    <div className="subpage">
      <div className="section-register">
        <span>NULLCS / DESKTOP APPLICATION</span>
        <span>WINDOWS x64 / BETA</span>
      </div>
      <div className="download-layout">
        <div>
          <h1>
            Look closer.
            <br />
            <em>Locally.</em>
          </h1>
          <p className="subpage-intro">
            Analyze a saved CS2 replay on your computer. Compare players,
            find unusual behavior, and save a report.
          </p>
          <div style={{ marginTop: 32 }}>
            {download ? (
              <a href={download} className="instrument-button">
                Download for Windows <Download size={18} />
              </a>
            ) : (
              <button disabled className="instrument-button">
                Windows release in preparation <Download size={18} />
              </button>
            )}
          </div>
          {download === publishedRelease.downloadUrl && (
            <details className="download-status">
              <summary>Version {publishedRelease.version} &middot; Checksum</summary>
              <p>Compare this SHA-256 with the downloaded installer.</p>
              <code style={{ overflowWrap: "anywhere" }}>{publishedRelease.sha256}</code>
            </details>
          )}
          <p className="download-status">
            {download
              ? "Community beta: this Windows installer is unsigned and may show an unknown-publisher warning. Download only from the linked GitHub release; do not disable security protections."
              : "The desktop community beta is being prepared. The download will appear here when it is published."}
          </p>
          <p className="technical-label" style={{ marginTop: 24 }}>
            WINDOWS 10/11 / 64-BIT / RUNS ON YOUR COMPUTER
          </p>
          <p className="download-status">
            Beta 5 includes the retrained models. The report now groups repeated hits
            within a fight and shows long-range timing only when the replay supports it.
          </p>
        </div>
        <div className="download-art">
          <a
            className="report-preview"
            href={reportCapture}
            target="_blank"
            rel="noreferrer"
          >
            <Image
              src={reportCapture}
              alt="NullCS on de_inferno showing all ten players ranked by review score, with evidence confidence and signal bands"
              width={1500}
              height={1000}
              loading="eager"
              sizes="(max-width: 1000px) 90vw, (max-width: 1510px) 41vw, 620px"
            />
            <span className="data-caption">
              <span>Desktop report / de_inferno · 10 players scored</span>
              <span>Full size <ArrowUpRight size={14} aria-hidden="true" /></span>
            </span>
          </a>
        </div>
      </div>
      <dl className="spec-list">
        <div>
          <dt>01 / Your data stays local</dt>
          <dd>
            Choose or drop a .dem replay file up to 1 GiB. Your computer runs the analysis.
            No account or demo upload is required.
          </dd>
        </div>
        <div>
          <dt>02 / Results you can read</dt>
          <dd>
            See which players are ranked first for review, compare their scores
            in charts, and save a text report. A built-in guide explains the scores.
          </dd>
        </div>
        <div>
          <dt>03 / Everything included</dt>
          <dd>
            The installer includes the models and analysis software.
            You do not need to install programming tools.
          </dd>
        </div>
        <div>
          <dt>04 / Keep the client current</dt>
          <dd>
            Automatic updates are not configured in this beta. Check GitHub
            Releases for new installers. Updates include fixes for reading demos and changes to the models.
          </dd>
        </div>
      </dl>
      <p className="release-note">
        <strong>Research beta.</strong> We are testing changes and training on more data as it becomes
        available. Some replays show clear cheating; others need more context.
        The app can make mistakes and analyzes one match at a time. Comparing
        a player across several matches is planned, not available yet.
      </p>
      <a
        className="text-link"
        style={{ marginTop: 35 }}
        href="https://github.com/gjones01/NullCS"
        target="_blank"
        rel="noreferrer"
      >
        Source code and release notes <ArrowUpRight size={16} />
      </a>
    </div>
  );
}
