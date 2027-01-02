import { ReactNode } from "react";
import { ThemeProvider } from "@/context/theme-provider";
import { ApiProvider } from "@/api";
import { IconContext } from "react-icons";
import { TooltipProvider } from "@/components/ui/tooltip";
import { StatusBarMessagesProvider } from "@/context/statusbar-provider";
import { LanguageProvider } from "./language-provider";
import { StreamingSettingsProvider } from "./streaming-settings-provider";
import { AuthProvider } from "./auth-provider";
import FirstPasswordGate from "@/components/auth/FirstPasswordGate";

type TProvidersProps = {
  children: ReactNode;
};

function providers({ children }: TProvidersProps) {
  return (
    <AuthProvider>
      <ThemeProvider defaultTheme="light" storageKey="frigate-ui-theme">
        <LanguageProvider>
          <FirstPasswordGate>
            <ApiProvider>
              <TooltipProvider>
                <IconContext.Provider value={{ size: "20" }}>
                  <StatusBarMessagesProvider>
                    <StreamingSettingsProvider>
                      {children}
                    </StreamingSettingsProvider>
                  </StatusBarMessagesProvider>
                </IconContext.Provider>
              </TooltipProvider>
            </ApiProvider>
          </FirstPasswordGate>
        </LanguageProvider>
      </ThemeProvider>
    </AuthProvider>
  );
}

export default providers;
