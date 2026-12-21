let accessToken: string | null = null;

export function getAccessToken(): string | null {
  return accessToken;
}

export function setAccessToken(token: string | null): void {
  const normalized = token?.trim().replace(/^Bearer\s+/i, "") ?? "";
  accessToken = normalized || null;
}
