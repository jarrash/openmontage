import { Fragment, type CSSProperties } from "react";
import {
  interpolate,
  spring,
  useCurrentFrame,
  useVideoConfig,
  type SpringConfig,
} from "remotion";
import { splitTitle } from "../lib/splitTitle";
import { RTL_CHAR, detectDirection } from "./CaptionOverlay";

type AnimatedTitleProps = {
  text: string;
  /** Frames between one letter's entrance and the next. */
  stagger: number;
  delay?: number;
  /** Pixels each letter rises as it enters. */
  rise: number;
  springConfig: Partial<SpringConfig>;
  /** Color for a letter, given its position and its word's position. */
  colorAt?: (letter: number, word: number) => string;
  style?: CSSProperties;
};

/**
 * Letter-by-letter title entrance. Words wrap whole.
 *
 * Arabic-script letters change shape to join their neighbors, and boxing them
 * separately breaks both the joins and the reading order. Titles containing
 * right-to-left text therefore fade in word by word, as plain inline text.
 */
export const AnimatedTitle: React.FC<AnimatedTitleProps> = ({
  text,
  stagger,
  delay = 0,
  rise,
  springConfig,
  colorAt,
  style,
}) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const words = splitTitle(text);
  const byWord = RTL_CHAR.test(text);
  const direction = detectDirection(words.map((w) => ({ word: w.letters.join("") })));
  const entrance = (position: number) =>
    spring({ frame: frame - delay - position * stagger, fps, config: springConfig });

  return (
    <div
      dir={direction}
      style={{
        textAlign: "center",
        ...style,
        ...(byWord ? { letterSpacing: "normal" } : {}),
      }}
    >
      {words.map(({ start, letters }, w) => (
        <Fragment key={w}>
          {w > 0 && " "}
          {byWord ? (
            <span style={{ opacity: entrance(start), color: colorAt?.(start, start) }}>
              {letters.join("")}
            </span>
          ) : (
            <span style={{ display: "inline-block", maxWidth: "100%" }}>
              {letters.map((letter, i) => {
                const progress = entrance(start + i);
                return (
                  <span
                    key={i}
                    style={{
                      display: "inline-block",
                      opacity: progress,
                      transform: `translateY(${interpolate(progress, [0, 1], [rise, 0])}px)`,
                      color: colorAt?.(start + i, start),
                    }}
                  >
                    {letter}
                  </span>
                );
              })}
            </span>
          )}
        </Fragment>
      ))}
    </div>
  );
};
