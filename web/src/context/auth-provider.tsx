import axios from "axios";
import { useEffect, useRef, useState } from "react";
import useSWR from "swr";
import { AuthContext, AuthState } from "./auth-context";

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [auth, setAuth] = useState<AuthState>({
    user: null,
    allowedCameras: [],
    fullCameraAccess: false,
    isLoading: true,
    isAuthenticated: false,
  });

  const {
    data: profile,
    error,
    mutate,
  } = useSWR("/profile", {
    revalidateOnFocus: false,
    revalidateOnReconnect: true,
    fetcher: (url) =>
      axios
        .get(url, {
          withCredentials: true,
          // nginx keeps an answer for a few seconds, and right after a changed
          // password the old one would ask for it again
          headers: { "X-CACHE-BYPASS": 1 },
        })
        .then((res) => res.data),
  });

  const passwordChangeRequired =
    profile || error ? profile?.password_change_required === true : undefined;

  // the password can be reset while a page is open: then every request is
  // refused with this header, and the profile says what to do
  const isAsking = useRef(false);
  useEffect(() => {
    const interceptor = axios.interceptors.response.use(
      undefined,
      (refusal) => {
        if (
          axios.isAxiosError(refusal) &&
          refusal.response?.status === 403 &&
          refusal.response.headers["x-password-change-required"] &&
          !isAsking.current
        ) {
          isAsking.current = true;
          mutate()
            .catch(() => undefined)
            .finally(() => (isAsking.current = false));
        }
        return Promise.reject(refusal);
      },
    );
    return () => axios.interceptors.response.eject(interceptor);
  }, [mutate]);

  useEffect(() => {
    if (error) {
      if (axios.isAxiosError(error) && error.response?.status === 401) {
        // auth required but not logged in
        setAuth({
          user: null,
          allowedCameras: [],
          fullCameraAccess: false,
          isLoading: false,
          isAuthenticated: true,
        });
      }
      return;
    }

    if (profile) {
      if (profile.username && profile.username !== "anonymous") {
        const newUser = {
          username: profile.username,
          role: profile.role || "viewer",
        };

        const allowedCameras = Array.isArray(profile.allowed_cameras)
          ? profile.allowed_cameras
          : [];
        setAuth({
          user: newUser,
          allowedCameras,
          fullCameraAccess: profile.full_camera_access === true,
          isLoading: false,
          isAuthenticated: true,
        });
      } else {
        // Unauthenticated mode (anonymous)
        setAuth({
          user: null,
          allowedCameras: [],
          fullCameraAccess: profile.full_camera_access === true,
          isLoading: false,
          isAuthenticated: false,
        });
      }
    }
  }, [profile, error]);

  const login = (user: AuthState["user"]) => {
    setAuth((current) => ({
      ...current,
      user,
      isLoading: false,
      isAuthenticated: true,
    }));
  };

  const logout = () => {
    setAuth({
      user: null,
      allowedCameras: [],
      fullCameraAccess: false,
      isLoading: false,
      isAuthenticated: true,
    });
    axios.get("/logout", { withCredentials: true });
  };

  return (
    <AuthContext value={{ auth, passwordChangeRequired, login, logout }}>
      {children}
    </AuthContext>
  );
}
