import { createContext, useContext } from "react";

import type { Api } from "@/api/client";

export interface AuthContextValue {
  api: Api;
  signOut: () => void;
  /** Start a fresh sign-in (used when the session has ended). */
  signIn: () => void;
  /** Sign in again with a password prompt, for actions that need a fresh sign-in. */
  reauthenticate: () => void;
}

export const AuthContext = createContext<AuthContextValue | null>(null);

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside <AuthProvider>");
  return ctx;
}
