# NullCS desktop

The Tauri window loads `src/main.tsx` and `DesktopApp.tsx`. Run `npm.cmd run desktop:dev` from `main/ui/web` with the normal desktop prerequisites and prepared resources. Vite alone shows the interface without native file access or analysis. For an existing local Windows release build, run `.\src-tauri\target\release\nullcs-desktop.exe` in place. Keep its adjacent resources directory.

## Reviewing a demo

Drop one CS2 demo anywhere in the main window or use **Browse files**. Select **Analyze demo**. The progress display follows the local service's stage and shows elapsed time. If a read fails, the retry action reconnects to the same job. Removing the selection clears the view. There is no new cancellation API.

The roster follows the order supplied by the local engine. Use Tab and Enter to expand a player. **Score guide** includes coverage notes, warnings, model identity and a link to the research site. **Compare scores** opens the historical reference. Escape closes dialogs.

- **Simple report** writes a UTF-8 summary with a 24-cell name field. Names are shortened at grapheme boundaries on supported WebViews. Character widths vary with the viewer's fonts.
- **Detailed report** adds the complete desktop result as JSON including identities, model provenance, coverage and original numerical precision. Review it before sharing.

Sound and motion preferences stay in local WebView storage. System reduced motion takes priority. Audio cues can be suppressed by the host until the first user interaction.

## Implementation notes

- The site portrait is copied from `../site/public/assets/observatory/ct-portrait.webp`. The static CSS mask and pointer transform replace the old continuously drawn desktop canvas. Locally bundled font files include their licenses in Settings.
- `desktop.css` defines shared typography, color, focus, motion and panel styles. `intake.css` and `review.css` style the workflow screens. `components/Instrument.tsx` provides the wordmark geometry, icons, dialogs and bounded character reveal. `lib/feedback.ts` synthesizes short sound cues.
- `lib/match-report.ts` formats the existing desktop API response. Only raw scores from the model matching the bundled reference receive display bands. A missing score is displayed separately from a zero.
- The only native interface change allows the existing browser command to open exactly `https://www.nullcs.app/about` after a user clicks Methodology. No additional external domain patterns, file permissions or analytical endpoints were added.

## Checks

From `main/ui/web` with dependencies and backend resources prepared, run these checks in PowerShell.

```powershell
node --experimental-strip-types --test tests/report-context.test.mjs tests/match-report.test.mjs
npm.cmd run build
cargo test --locked --release --lib --manifest-path src-tauri/Cargo.toml
```

The ordinary Tauri packaging command still prepares the backend. For parity testing keep the same verified backend, parser and model as the baseline. Compare the entire ordered players array, coverage counts, parser version and model identity from both desktop responses. Job IDs and filenames can vary across runs.
