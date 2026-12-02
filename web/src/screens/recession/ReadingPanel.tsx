/**
 * How to read this score, `<section id="reading">`: three columns (four, two by two, when the revised model serves
 * the NY Fed benchmark) in one tile under the hero
 * row that say what the headline number is (a class-balanced model score, not
 * a calibrated probability), which months the headline and the Sensitivity
 * sliders each read, and how small the training sample is. Copy only: the
 * words and their served fields are built in reading-copy.ts; no number on
 * the page changes and nothing is computed here.
 */

import { Card, SectionHeader } from "../../components";
import Disclosure from "../shared/Disclosure";
import { Caption, MISSING, StateNote, eyebrowStyle } from "../shared/screen-ui";
import { readingTiles } from "./reading-copy";
import type { RecessionPanelProps } from "./panel-props";

export default function ReadingPanel({ m, status }: RecessionPanelProps): JSX.Element {
  const ready = status === "ready" && m != null;
  const tiles = ready && m ? readingTiles(m) : [];
  return (
    <Card as="section" variant="panel" id="reading" style={{ minWidth: 0 }}>
      <SectionHeader layout="panel" title="How to read this score" description="What the number is, which months it reads, and its limits" />
      {ready && m ? (
        // One tile with three plain columns (not three tiles): the columns differ in length, and three
        // stretched tiles would leave blank tails (G2) while unstretched ones would break row symmetry (G3).
        <Card variant="tile" padding="12px 18px" style={{ minWidth: 0 }}>
          <div className="mrr-rec-reading" data-tiles={tiles.length}>
            {tiles.map((t) => (
              <div key={t.id} style={{ minWidth: 0 }} data-reading={t.id}>
                <h3 style={{ ...eyebrowStyle, margin: 0 }}>{t.title}</h3>
                <Caption as="p" style={{ color: "var(--text-2)", maxWidth: "none" }}>
                  {t.text}
                </Caption>
                {t.more ? (
                  <Disclosure variant="quiet" title="Details">
                    <Caption style={{ marginTop: 0, maxWidth: "none" }}>{t.more}</Caption>
                  </Disclosure>
                ) : null}
              </div>
            ))}
          </div>
        </Card>
      ) : (
        <Card variant="tile">
          <StateNote loading={status === "loading"} error={status === "error"} missing={MISSING.recession} />
        </Card>
      )}
    </Card>
  );
}
