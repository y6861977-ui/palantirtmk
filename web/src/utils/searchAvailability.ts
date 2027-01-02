import axios from "axios";

/** Messages returned by servers without a usable semantic search index. */
export function isSemanticSearchUnavailable(error: unknown): boolean {
  if (!axios.isAxiosError(error) || error.response?.status !== 400)
    return false;
  return [
    "Semantic search is not enabled",
    "Semantic search is not available, its tables could not be opened",
  ].includes(error.response.data?.message);
}
