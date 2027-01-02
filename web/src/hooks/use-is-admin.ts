import { useContext } from "react";
import { AuthContext } from "@/context/auth-context";

export function useIsAdmin() {
  const { auth } = useContext(AuthContext);
  const isAdmin =
    !auth.isLoading &&
    ((auth.isAuthenticated && auth.user?.role === "admin") ||
      auth.user?.role === undefined);
  return isAdmin;
}

/** False while the profile still loads; useIsAdmin() is true until then. */
export function useIsConfirmedAdmin() {
  const { auth } = useContext(AuthContext);
  return useIsAdmin() && !auth.isLoading;
}
