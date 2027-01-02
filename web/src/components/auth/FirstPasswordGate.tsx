import { ReactNode, useContext } from "react";
import { AuthContext } from "@/context/auth-context";
import FirstPasswordScreen from "./FirstPasswordScreen";

/**
 * Keeps the interface closed until the generated password is changed. It waits
 * for the profile first: otherwise the pages, the websocket and the config
 * would all start and be refused.
 */
export default function FirstPasswordGate({
  children,
}: {
  children: ReactNode;
}) {
  const { passwordChangeRequired } = useContext(AuthContext);

  if (passwordChangeRequired === undefined) {
    return null;
  }

  return passwordChangeRequired ? <FirstPasswordScreen /> : children;
}
