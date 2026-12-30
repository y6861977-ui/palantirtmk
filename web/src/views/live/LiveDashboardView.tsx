import CameraDisabledNotice from "@/components/camera/CameraDisabledNotice";
import { useFrigateReviews } from "@/api/ws";
import Brand from "@/components/Brand";
import AccountSettings from "@/components/menu/AccountSettings";
import { CameraGroupSelector } from "@/components/filter/CameraGroupSelector";
import { LiveGridIcon, LiveListIcon } from "@/components/icons/LiveIcons";
import { AnimatedEventCard } from "@/components/card/AnimatedEventCard";
import BirdseyeLivePlayer from "@/components/player/BirdseyeLivePlayer";
import LivePlayer from "@/components/player/LivePlayer";
import { Button } from "@/components/ui/button";
import { ScrollArea, ScrollBar } from "@/components/ui/scroll-area";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { useAllowedCameras } from "@/hooks/use-allowed-cameras";
import { useUserPersistence } from "@/hooks/use-user-persistence";
import {
  AllGroupsStreamingSettings,
  CameraConfig,
  FrigateConfig,
} from "@/types/frigateConfig";
import { ReviewSegment } from "@/types/review";
import {
  CSSProperties,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  isDesktop,
  isMobile,
  isMobileOnly,
  isTablet,
} from "react-device-detect";
import useSWR from "swr";
import DraggableGridLayout from "./DraggableGridLayout";
import LiveCameraCaption from "./LiveCameraCaption";
import LiveSummary from "./LiveSummary";
import { useCameraStatuses } from "@/hooks/use-camera-statuses";
import { IoClose } from "react-icons/io5";
import { LuLayoutDashboard } from "react-icons/lu";
import { cn } from "@/lib/utils";
import {
  AudioState,
  LivePlayerError,
  LivePlayerMode,
  StatsState,
  VolumeState,
} from "@/types/live";
import { FaCompress, FaExpand } from "react-icons/fa";
import useCameraLiveMode from "@/hooks/use-camera-live-mode";
import LiveContextMenu from "@/components/menu/LiveContextMenu";
import { useStreamingSettings } from "@/context/streaming-settings-provider";
import { useTranslation } from "react-i18next";
import { EmptyCard } from "@/components/card/EmptyCard";
import { BsFillCameraVideoOffFill } from "react-icons/bs";
import { AuthContext } from "@/context/auth-context";
import { useIsAdmin } from "@/hooks/use-is-admin";

function gridColumns(tileCount: number) {
  if (tileCount == 1) {
    return "grid-cols-1";
  }
  if (tileCount <= 4) {
    return "grid-cols-2";
  }
  return tileCount <= 9
    ? "grid-cols-2 xl:grid-cols-3"
    : "grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4";
}

/** Keep up to four cameras large, but not so large that they need scrolling. */
function fitToScreen(
  tileCount: number,
  fullscreen: boolean,
): CSSProperties | undefined {
  if (tileCount > 4) {
    return undefined;
  }
  const rows = tileCount > 2 ? 2 : 1;
  const columns = tileCount > 1 ? 2 : 1;
  // top bar, summary, camera groups and status bar
  const reserved = fullscreen ? 5 : 16.5;
  return {
    maxWidth: `min(100%, calc((100dvh - ${reserved}rem - ${rows * 4}rem) / ${rows} * 16 / 9 * ${columns}))`,
  };
}

type LiveDashboardViewProps = {
  cameras: CameraConfig[];
  cameraGroup: string;
  includeBirdseye: boolean;
  onSelectCamera: (camera: string) => void;
  fullscreen: boolean;
  toggleFullscreen: () => void;
};
export default function LiveDashboardView({
  cameras,
  cameraGroup,
  includeBirdseye,
  onSelectCamera,
  fullscreen,
  toggleFullscreen,
}: LiveDashboardViewProps) {
  const { t } = useTranslation(["views/live"]);

  const { data: config } = useSWR<FrigateConfig>("config");

  // layout

  const [mobileLayout, setMobileLayout] = useUserPersistence<"grid" | "list">(
    "live-layout",
    isDesktop ? "grid" : "list",
  );

  const [isEditMode, setIsEditMode] = useState<boolean>(false);
  const containerRef = useRef<HTMLDivElement>(null);
  const birdseyeContainerRef = useRef<HTMLDivElement>(null);

  // recent events

  const eventUpdate = useFrigateReviews();
  const allowedCameras = useAllowedCameras();

  const alertCameras = useMemo(() => {
    if (!config) {
      return null;
    }

    if (cameraGroup == "default") {
      return Object.values(config.cameras)
        .filter((cam) => cam.ui.dashboard && allowedCameras.includes(cam.name))
        .map((cam) => cam.name)
        .join(",");
    }

    if (includeBirdseye && cameras.length == 0) {
      return Object.values(config.cameras)
        .filter(
          (cam) => cam.birdseye.enabled && allowedCameras.includes(cam.name),
        )
        .map((cam) => cam.name)
        .join(",");
    }

    return cameras
      .map((cam) => cam.name)
      .filter((cam) => config.camera_groups[cameraGroup]?.cameras.includes(cam))
      .join(",");
  }, [cameras, cameraGroup, config, includeBirdseye, allowedCameras]);

  const { data: allEvents, mutate: updateEvents } = useSWR<ReviewSegment[]>([
    "review",
    {
      limit: 10,
      severity: "alert",
      reviewed: 0,
      cameras: alertCameras,
    },
  ]);

  useEffect(() => {
    if (!eventUpdate) {
      return;
    }

    // if event is ended and was saved, update events list
    if (eventUpdate.after.severity == "alert") {
      if (
        eventUpdate.type == "end" ||
        eventUpdate.type == "new" ||
        eventUpdate.type == "genai"
      ) {
        setTimeout(
          () => updateEvents(),
          eventUpdate.type == "end" ? 1000 : 6000,
        );
      } else if (
        eventUpdate.before.data.objects.length <
        eventUpdate.after.data.objects.length
      ) {
        setTimeout(() => updateEvents(), 5000);
      }

      return;
    }
  }, [eventUpdate, updateEvents]);

  const events = useMemo(() => {
    if (!allEvents) {
      return [];
    }

    const date = new Date();
    date.setHours(date.getHours() - 1);
    const cutoff = date.getTime() / 1000;
    return allEvents.filter((event) => event.start_time > cutoff);
  }, [allEvents]);

  // camera live views

  const [windowVisible, setWindowVisible] = useState(true);
  const visibilityListener = useCallback(() => {
    setWindowVisible(document.visibilityState == "visible");
  }, []);

  useEffect(() => {
    addEventListener("visibilitychange", visibilityListener);

    return () => {
      removeEventListener("visibilitychange", visibilityListener);
    };
  }, [visibilityListener]);

  const [visibleCameras, setVisibleCameras] = useState<string[]>([]);
  const visibleCameraObserver = useRef<IntersectionObserver | null>(null);
  useEffect(() => {
    const visibleCameras = new Set<string>();
    visibleCameraObserver.current = new IntersectionObserver(
      (entries) => {
        entries.forEach((entry) => {
          const camera = (entry.target as HTMLElement).dataset.camera;

          if (!camera) {
            return;
          }

          if (entry.isIntersecting) {
            visibleCameras.add(camera);
          } else {
            visibleCameras.delete(camera);
          }

          setVisibleCameras([...visibleCameras]);
        });
      },
      { threshold: 0.5 },
    );

    return () => {
      visibleCameraObserver.current?.disconnect();
    };
  }, []);

  const [globalAutoLive] = useUserPersistence("autoLiveView", true);

  const { allGroupsStreamingSettings, setAllGroupsStreamingSettings } =
    useStreamingSettings();

  const currentGroupStreamingSettings = useMemo(() => {
    if (cameraGroup && cameraGroup != "default" && allGroupsStreamingSettings) {
      return allGroupsStreamingSettings[cameraGroup];
    }
  }, [allGroupsStreamingSettings, cameraGroup]);

  const cameraRef = useCallback(
    (node: HTMLElement | null) => {
      if (!visibleCameraObserver.current) {
        return;
      }

      try {
        if (node) visibleCameraObserver.current.observe(node);
      } catch {
        // no op
      }
    },
    // we need to listen on the value of the ref
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [visibleCameraObserver.current],
  );

  const activeStreams = useMemo(() => {
    const streams: { [cameraName: string]: string } = {};
    cameras.forEach((camera) => {
      const availableStreams = camera.live.streams || {};
      const streamNameFromSettings =
        currentGroupStreamingSettings?.[camera.name]?.streamName || "";
      const streamExists =
        streamNameFromSettings &&
        Object.values(availableStreams).includes(streamNameFromSettings);

      const streamName = streamExists
        ? streamNameFromSettings
        : Object.values(availableStreams)[0] || "";

      streams[camera.name] = streamName;
    });
    return streams;
  }, [cameras, currentGroupStreamingSettings]);

  // Per-camera streaming-technology choice from the camera group settings.
  const preferredModes = useMemo(() => {
    const modes: { [cameraName: string]: LivePlayerMode | undefined } = {};
    cameras.forEach((camera) => {
      modes[camera.name] =
        currentGroupStreamingSettings?.[camera.name]?.playerMode;
    });
    return modes;
  }, [cameras, currentGroupStreamingSettings]);

  const {
    preferredLiveModes,
    setPreferredLiveModes,
    resetPreferredLiveMode,
    isRestreamedStates,
    supportsAudioOutputStates,
    streamMetadata,
    webRTCUsableStates,
  } = useCameraLiveMode(cameras, windowVisible, activeStreams, preferredModes);

  const birdseyeConfig = useMemo(() => config?.birdseye, [config]);

  const handleError = useCallback(
    (cameraName: string, error: LivePlayerError) => {
      setPreferredLiveModes((prevModes) => {
        const newModes = { ...prevModes };
        if (
          (error === "mse-decode" || error === "mse-codec") &&
          webRTCUsableStates[cameraName]
        ) {
          newModes[cameraName] = "webrtc";
        } else {
          newModes[cameraName] = "jsmpeg";
        }
        return newModes;
      });
    },
    [setPreferredLiveModes, webRTCUsableStates],
  );

  // audio states

  const [audioStates, setAudioStates] = useState<AudioState>({});
  const [volumeStates, setVolumeStates] = useState<VolumeState>({});
  const [statsStates, setStatsStates] = useState<StatsState>({});

  const toggleStats = (cameraName: string): void => {
    setStatsStates((prev) => ({
      ...prev,
      [cameraName]: !prev[cameraName],
    }));
  };

  useEffect(() => {
    const initialAudioStates: AudioState = {};
    const initialVolumeStates: VolumeState = {};

    Object.entries(currentGroupStreamingSettings ?? {}).forEach(
      ([camera, cameraSettings]) => {
        initialAudioStates[camera] = cameraSettings.playAudio ?? false;
        initialVolumeStates[camera] = cameraSettings.volume ?? 1;
      },
    );

    setAudioStates(initialAudioStates);
    setVolumeStates(initialVolumeStates);
  }, [currentGroupStreamingSettings, cameraGroup]);

  const toggleAudio = (cameraName: string): void => {
    setAudioStates((prev) => ({
      ...prev,
      [cameraName]: !prev[cameraName],
    }));
  };

  const onSaveMuting = useCallback(
    (playAudio: boolean) => {
      if (
        !cameraGroup ||
        !allGroupsStreamingSettings ||
        cameraGroup == "default"
      ) {
        return;
      }

      const existingGroupSettings =
        allGroupsStreamingSettings[cameraGroup] || {};

      const updatedSettings: AllGroupsStreamingSettings = {
        ...Object.fromEntries(
          Object.entries(allGroupsStreamingSettings || {}).filter(
            ([key]) => key !== cameraGroup,
          ),
        ),
        [cameraGroup]: {
          ...existingGroupSettings,
          ...Object.fromEntries(
            Object.entries(existingGroupSettings).map(
              ([cameraName, settings]) => [
                cameraName,
                {
                  ...settings,
                  playAudio: playAudio,
                },
              ],
            ),
          ),
        },
      };

      setAllGroupsStreamingSettings?.(updatedSettings);
    },
    [cameraGroup, allGroupsStreamingSettings, setAllGroupsStreamingSettings],
  );

  const muteAll = (): void => {
    const updatedStates: Record<string, boolean> = {};
    visibleCameras.forEach((cameraName) => {
      updatedStates[cameraName] = false;
    });
    setAudioStates(updatedStates);
    onSaveMuting(false);
  };

  const unmuteAll = (): void => {
    const updatedStates: Record<string, boolean> = {};
    visibleCameras.forEach((cameraName) => {
      updatedStates[cameraName] = true;
    });
    setAudioStates(updatedStates);
    onSaveMuting(true);
  };

  const statuses = useCameraStatuses(cameras);

  // the default dashboard, and every group on a phone, is a plain grid; other
  // groups use the layout the user arranged
  const plainGrid = !cameraGroup || cameraGroup == "default" || isMobileOnly;
  const isGrid = mobileLayout == "grid";
  const tileCount =
    cameras.length + (includeBirdseye && birdseyeConfig?.enabled ? 1 : 0);

  return (
    <div
      className="scrollbar-container size-full select-none overflow-y-auto bg-background [scrollbar-gutter:stable]"
      ref={containerRef}
    >
      {isMobile && !fullscreen && (
        <header className="flex h-[3.75rem] items-center justify-between border-b border-secondary-highlight bg-background_alt pl-4 pr-2">
          <Brand nameClassName="text-lg" />
          <AccountSettings />
        </header>
      )}
      <div
        className={cn(
          fullscreen ? "p-2" : "flex flex-col gap-3 px-4 pb-6 pt-4 xl:px-8",
        )}
      >
        {!fullscreen && (
          <>
            <LiveSummary
              cameras={cameras}
              statuses={statuses}
              inGroup={cameraGroup !== "default"}
            />
            <div className="relative flex min-w-0 items-center justify-between gap-3">
              <div className="min-w-0 flex-1">
                <CameraGroupSelector />
              </div>
              {isMobile && plainGrid && (
                <div className="flex shrink-0 items-center gap-1">
                  <Button
                    className={cn("h-11", isGrid && "bg-accent")}
                    aria-label={t("layout.grid")}
                    aria-pressed={isGrid}
                    size="sm"
                    onClick={() => setMobileLayout("grid")}
                  >
                    <div className="size-5">
                      <LiveGridIcon layout={mobileLayout} />
                    </div>
                  </Button>
                  <Button
                    className={cn("h-11", !isGrid && "bg-accent")}
                    aria-label={t("layout.list")}
                    aria-pressed={!isGrid}
                    size="sm"
                    onClick={() => setMobileLayout("list")}
                  >
                    <div className="size-5">
                      <LiveListIcon layout={mobileLayout} />
                    </div>
                  </Button>
                </div>
              )}
              {isDesktop && plainGrid && (
                <Tooltip>
                  <TooltipTrigger asChild>
                    <Button
                      size="icon"
                      variant="outline"
                      className="size-11 shrink-0"
                      aria-label={
                        fullscreen
                          ? t("button.exitFullscreen", { ns: "common" })
                          : t("button.fullscreen", { ns: "common" })
                      }
                      onClick={toggleFullscreen}
                    >
                      {fullscreen ? (
                        <FaCompress className="size-5" aria-hidden />
                      ) : (
                        <FaExpand className="size-5" aria-hidden />
                      )}
                    </Button>
                  </TooltipTrigger>
                  <TooltipContent>
                    {fullscreen
                      ? t("button.exitFullscreen", { ns: "common" })
                      : t("button.fullscreen", { ns: "common" })}
                  </TooltipContent>
                </Tooltip>
              )}
              {!plainGrid && isTablet && (
                <Button
                  className={cn(
                    "h-11 shrink-0",
                    isEditMode && "bg-selected text-selected-foreground",
                  )}
                  aria-label={
                    isEditMode
                      ? t("editLayout.exitEdit")
                      : t("editLayout.label")
                  }
                  size="sm"
                  onClick={() =>
                    setIsEditMode((prevIsEditMode) => !prevIsEditMode)
                  }
                >
                  {isEditMode ? (
                    <IoClose className="size-5" />
                  ) : (
                    <LuLayoutDashboard className="size-5" />
                  )}
                </Button>
              )}
            </div>
          </>
        )}

        {fullscreen && (
          <div className="mb-2 flex justify-end">
            {isDesktop && plainGrid && (
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    size="icon"
                    variant="outline"
                    className="size-11 shrink-0"
                    aria-label={
                      fullscreen
                        ? t("button.exitFullscreen", { ns: "common" })
                        : t("button.fullscreen", { ns: "common" })
                    }
                    onClick={toggleFullscreen}
                  >
                    {fullscreen ? (
                      <FaCompress className="size-5" aria-hidden />
                    ) : (
                      <FaExpand className="size-5" aria-hidden />
                    )}
                  </Button>
                </TooltipTrigger>
                <TooltipContent>
                  {fullscreen
                    ? t("button.exitFullscreen", { ns: "common" })
                    : t("button.fullscreen", { ns: "common" })}
                </TooltipContent>
              </Tooltip>
            )}
          </div>
        )}

        <div className="space-y-2 empty:hidden">
          {cameras.map((camera) => (
            <CameraDisabledNotice key={camera.name} camera={camera} />
          ))}
        </div>
        {cameras.length == 0 && !includeBirdseye ? (
          <NoCameraView cameraGroup={cameraGroup} />
        ) : (
          <>
            {!fullscreen && events && events.length > 0 && (
              <ScrollArea>
                <TooltipProvider>
                  <div className="flex items-center gap-2 px-1">
                    {events.map((event) => {
                      return (
                        <AnimatedEventCard
                          key={event.id}
                          event={event}
                          selectedGroup={cameraGroup}
                          updateEvents={updateEvents}
                        />
                      );
                    })}
                  </div>
                </TooltipProvider>
                <ScrollBar orientation="horizontal" />
              </ScrollArea>
            )}

            {plainGrid ? (
              <>
                <div
                  className={cn(
                    "mt-1 grid grid-cols-1 gap-x-3 gap-y-5 md:gap-x-6",
                    isGrid && gridColumns(tileCount),
                    "mx-auto w-full",
                  )}
                  style={
                    isDesktop ? fitToScreen(tileCount, fullscreen) : undefined
                  }
                >
                  {includeBirdseye && birdseyeConfig?.enabled && (
                    <div
                      className={(() => {
                        const aspectRatio =
                          birdseyeConfig.width / birdseyeConfig.height;
                        if (aspectRatio > 2) {
                          return `${mobileLayout == "grid" && "col-span-2"} aspect-wide`;
                        } else if (aspectRatio < 1) {
                          return `${mobileLayout == "grid" && "row-span-2 h-full"} aspect-tall`;
                        } else {
                          return "aspect-video";
                        }
                      })()}
                      ref={birdseyeContainerRef}
                    >
                      <BirdseyeLivePlayer
                        birdseyeConfig={birdseyeConfig}
                        liveMode={birdseyeConfig.restream ? "mse" : "jsmpeg"}
                        onClick={() => onSelectCamera("birdseye")}
                        containerRef={birdseyeContainerRef}
                      />
                    </div>
                  )}
                  {cameras.map((camera, index) => {
                    const spans = isGrid && tileCount > 1;
                    let grow = "aspect-video";
                    let span;
                    const aspectRatio =
                      camera.detect.width / camera.detect.height;
                    if (aspectRatio > 2) {
                      grow = "aspect-wide";
                      span = spans && "col-span-2";
                    } else if (aspectRatio < 1) {
                      grow = cn("aspect-tall", spans && "h-full");
                      span = spans && "row-span-2 h-full";
                    }
                    const availableStreams = camera.live.streams || {};
                    const firstStreamEntry =
                      Object.values(availableStreams)[0] || "";

                    const streamNameFromSettings =
                      currentGroupStreamingSettings?.[camera.name]
                        ?.streamName || "";
                    const streamExists =
                      streamNameFromSettings &&
                      Object.values(availableStreams).includes(
                        streamNameFromSettings,
                      );

                    const streamName = streamExists
                      ? streamNameFromSettings
                      : firstStreamEntry;
                    const streamType =
                      currentGroupStreamingSettings?.[camera.name]?.streamType;
                    const autoLive =
                      streamType !== undefined
                        ? streamType !== "no-streaming"
                        : undefined;
                    const showStillWithoutActivity =
                      currentGroupStreamingSettings?.[camera.name]
                        ?.streamType !== "continuous";
                    const useWebGL =
                      currentGroupStreamingSettings?.[camera.name]
                        ?.compatibilityMode || false;
                    return (
                      <div
                        key={camera.name}
                        className={cn("flex min-w-0 flex-col gap-2.5", span)}
                      >
                        <LiveContextMenu
                          className={cn(grow, span && "min-h-0 flex-1")}
                          camera={camera.name}
                          cameraGroup={cameraGroup}
                          streamName={streamName}
                          preferredLiveMode={
                            preferredLiveModes[camera.name] ?? "mse"
                          }
                          isRestreamed={isRestreamedStates[camera.name]}
                          supportsAudio={
                            supportsAudioOutputStates[streamName]
                              ?.supportsAudio ?? false
                          }
                          audioState={audioStates[camera.name]}
                          toggleAudio={() => toggleAudio(camera.name)}
                          statsState={statsStates[camera.name]}
                          toggleStats={() => toggleStats(camera.name)}
                          volumeState={volumeStates[camera.name] ?? 1}
                          setVolumeState={(value) =>
                            setVolumeStates((prev) => ({
                              ...prev,
                              [camera.name]: value,
                            }))
                          }
                          muteAll={muteAll}
                          unmuteAll={unmuteAll}
                          resetPreferredLiveMode={() =>
                            resetPreferredLiveMode(camera.name)
                          }
                          config={config}
                          streamMetadata={streamMetadata}
                        >
                          <LivePlayer
                            cameraRef={cameraRef}
                            key={camera.name}
                            className={`${grow} bg-black`}
                            windowVisible={
                              windowVisible &&
                              visibleCameras.includes(camera.name)
                            }
                            cameraConfig={camera}
                            preferredLiveMode={
                              preferredLiveModes[camera.name] ?? "mse"
                            }
                            autoLive={autoLive ?? globalAutoLive}
                            showStillWithoutActivity={
                              showStillWithoutActivity ?? true
                            }
                            captioned
                            useWebGL={useWebGL}
                            playInBackground={false}
                            showStats={statsStates[camera.name]}
                            streamName={streamName}
                            onClick={() => onSelectCamera(camera.name)}
                            onError={(e) => handleError(camera.name, e)}
                            onResetLiveMode={() =>
                              resetPreferredLiveMode(camera.name)
                            }
                            playAudio={audioStates[camera.name] ?? false}
                            volume={volumeStates[camera.name] ?? 1}
                          />
                        </LiveContextMenu>
                        <LiveCameraCaption
                          camera={camera}
                          status={statuses[index]}
                          compact={isMobileOnly && isGrid}
                          onClick={() => onSelectCamera(camera.name)}
                        />
                      </div>
                    );
                  })}
                </div>
              </>
            ) : (
              <DraggableGridLayout
                cameras={cameras}
                cameraGroup={cameraGroup}
                containerRef={containerRef}
                cameraRef={cameraRef}
                includeBirdseye={includeBirdseye}
                onSelectCamera={onSelectCamera}
                windowVisible={windowVisible}
                visibleCameras={visibleCameras}
                isEditMode={isEditMode}
                setIsEditMode={setIsEditMode}
                fullscreen={fullscreen}
                toggleFullscreen={toggleFullscreen}
                preferredLiveModes={preferredLiveModes}
                handleError={handleError}
                resetPreferredLiveMode={resetPreferredLiveMode}
                isRestreamedStates={isRestreamedStates}
                supportsAudioOutputStates={supportsAudioOutputStates}
                streamMetadata={streamMetadata}
              />
            )}
          </>
        )}
      </div>
    </div>
  );
}

function NoCameraView({ cameraGroup }: { cameraGroup?: string }) {
  const { t } = useTranslation(["views/live"]);
  const { auth } = useContext(AuthContext);
  const isAdmin = useIsAdmin();

  const isDefault = cameraGroup === "default";
  const isRestricted = !isAdmin && auth.isAuthenticated;

  let type: "default" | "group" | "restricted";
  if (isRestricted) {
    type = "restricted";
  } else if (isDefault) {
    type = "default";
  } else {
    type = "group";
  }

  return (
    <div className="flex size-full items-center justify-center">
      <EmptyCard
        icon={<BsFillCameraVideoOffFill className="size-8" />}
        title={t(`noCameras.${type}.title`)}
        description={t(`noCameras.${type}.description`)}
        buttonText={
          type !== "restricted" && isDefault
            ? t("noCameras.default.buttonText")
            : undefined
        }
        link={
          type !== "restricted" && isDefault
            ? "/settings?page=cameraManagement"
            : undefined
        }
      />
    </div>
  );
}
