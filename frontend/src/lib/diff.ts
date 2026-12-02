/**
 * Text diff utilities for highlighting changes between original and proposed text.
 * Uses a simple character-level diff algorithm to identify additions, deletions, and modifications.
 */

export interface DiffSegment {
  type: 'unchanged' | 'added' | 'removed';
  text: string;
}

/**
 * Compute a character-level diff between two strings.
 * Returns an array of segments marking each part as unchanged, added, or removed.
 */
export function computeCharDiff(original: string, proposed: string): DiffSegment[] {
  // Handle empty strings
  if (!original && !proposed) return [];
  if (!original) return [{ type: 'added', text: proposed }];
  if (!proposed) return [{ type: 'removed', text: original }];

  // Use a simple word-based diff that's more readable than character-level
  return computeWordDiff(original, proposed);
}

/**
 * Word-level diff - easier to read than character-level.
 */
function computeWordDiff(original: string, proposed: string): DiffSegment[] {
  const origWords = tokenize(original);
  const propWords = tokenize(proposed);

  // Use longest common subsequence approach
  const lcs = getLongestCommonSubsequence(origWords, propWords);
  const result: DiffSegment[] = [];

  let origIdx = 0;
  let propIdx = 0;

  for (const lcsWord of lcs) {
    // Add removed words before this LCS match
    while (origIdx < origWords.length && origWords[origIdx] !== lcsWord) {
      result.push({ type: 'removed', text: origWords[origIdx] });
      origIdx++;
    }

    // Add added words before this LCS match
    while (propIdx < propWords.length && propWords[propIdx] !== lcsWord) {
      result.push({ type: 'added', text: propWords[propIdx] });
      propIdx++;
    }

    // Add the matching word
    if (origIdx < origWords.length && propIdx < propWords.length) {
      result.push({ type: 'unchanged', text: origWords[origIdx] });
      origIdx++;
      propIdx++;
    }
  }

  // Add remaining words
  while (origIdx < origWords.length) {
    result.push({ type: 'removed', text: origWords[origIdx] });
    origIdx++;
  }
  while (propIdx < propWords.length) {
    result.push({ type: 'added', text: propWords[propIdx] });
    propIdx++;
  }

  return result;
}

/**
 * Tokenize text into words while preserving spaces and punctuation.
 */
function tokenize(text: string): string[] {
  const tokens: string[] = [];
  let current = '';

  for (let i = 0; i < text.length; i++) {
    const char = text[i];
    // Keep track of spaces and punctuation separately
    if (/\s/.test(char)) {
      if (current) tokens.push(current);
      tokens.push(char);
      current = '';
    } else {
      current += char;
    }
  }

  if (current) tokens.push(current);
  return tokens;
}

/**
 * Find the longest common subsequence between two arrays.
 * Used to identify matching text between original and proposed versions.
 */
function getLongestCommonSubsequence(arr1: string[], arr2: string[]): string[] {
  const m = arr1.length;
  const n = arr2.length;

  // Create a 2D array to store lengths
  const dp: number[][] = Array(m + 1)
    .fill(null)
    .map(() => Array(n + 1).fill(0));

  // Fill the DP table
  for (let i = 1; i <= m; i++) {
    for (let j = 1; j <= n; j++) {
      if (arr1[i - 1] === arr2[j - 1]) {
        dp[i][j] = dp[i - 1][j - 1] + 1;
      } else {
        dp[i][j] = Math.max(dp[i - 1][j], dp[i][j - 1]);
      }
    }
  }

  // Reconstruct the LCS
  const lcs: string[] = [];
  let i = m;
  let j = n;

  while (i > 0 && j > 0) {
    if (arr1[i - 1] === arr2[j - 1]) {
      lcs.unshift(arr1[i - 1]);
      i--;
      j--;
    } else if (dp[i - 1][j] > dp[i][j - 1]) {
      i--;
    } else {
      j--;
    }
  }

  return lcs;
}

/**
 * Format diff segments as HTML for display.
 * Added text is highlighted, removed text is struck through.
 */
export function formatDiffAsHTML(segments: DiffSegment[]): string {
  return segments
    .map((seg) => {
      const escapedText = escapeHtml(seg.text);
      switch (seg.type) {
        case 'added':
          return `<mark style="background-color: #dcfce7; color: inherit; font-weight: 500;">${escapedText}</mark>`;
        case 'removed':
          return `<s style="color: #999; opacity: 0.7;">${escapedText}</s>`;
        case 'unchanged':
          return escapedText;
      }
    })
    .join('');
}

/**
 * Escape HTML special characters.
 */
function escapeHtml(text: string): string {
  const div = document.createElement('div');
  div.textContent = text;
  return div.innerHTML;
}
