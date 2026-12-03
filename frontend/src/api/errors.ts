/** An API error that keeps its HTTP status, so a 409 (changed elsewhere, or not allowed in this state) can be told
 * apart from other failures. The message is the server's user-facing `detail`. */
export class ApiError extends Error {
  constructor(public readonly status: number, message: string) {
    super(message);
    this.name = "ApiError";
  }
}
