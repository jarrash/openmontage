export interface TitleWord {
  /** Position of the word's first letter in the title, for staggering. */
  start: number;
  /** User-perceived letters: an emoji or accented letter is one entry. */
  letters: string[];
}

/** Split a title for animation without cutting emoji or accents apart. */
export function splitTitle(text: string): TitleWord[] {
  const segmenter = new Intl.Segmenter(undefined, { granularity: "grapheme" });
  const words: TitleWord[] = [];
  let start = 0;
  for (const word of text.split(/\s+/).filter(Boolean)) {
    const letters = Array.from(segmenter.segment(word), (s) => s.segment);
    words.push({ start, letters });
    start += letters.length + 1;
  }
  return words;
}
