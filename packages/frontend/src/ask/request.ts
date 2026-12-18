/**
 * What a caller hands Ask when it opens it. Both fields are optional: the
 * corner bubble opens Ask with nothing, a page chip opens it with the
 * question already typed and a line saying what the question is about.
 */
export interface AskRequest {
  /** Typed into the composer, ready to send or edit. */
  question?: string;
  /** Shown above the thread, e.g. "Trust summary, last 7 days". */
  context?: string;
}
