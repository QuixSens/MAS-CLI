// One icon family (Phosphor, MIT): drawn at one weight, solid when it stands for "on" or is the main action.
import type { Icon as Glyph } from "@phosphor-icons/react";
import { ArrowClockwise, ArrowCounterClockwise, ArrowLeft, ArrowRight, ArrowSquareOut, BookmarkSimple, CaretDown, CaretRight, ChartBar, Check,
  CircleNotch, ClockCounterClockwise, Cloud, Compass, CornersOut, DotsThree, DownloadSimple, Eye, FilmSlate, FolderSimple, Gear, GoogleDriveLogo,
  HouseSimple, Info, MagnifyingGlass, MonitorPlay, Pause, Play, PlayCircle, Plus, Shuffle, SidebarSimple, SpeakerHigh, SpeakerSlash, Star, Sparkle,
  Stack, Television, Trash, VideoCamera, WarningCircle, X, YoutubeLogo } from "@phosphor-icons/react";

const ICONS: Record<string, Glyph> = {
  home: HouseSimple, compass: Compass, bookmark: BookmarkSimple, history: ClockCounterClockwise, chart: ChartBar, folder: FolderSimple,
  settings: Gear, play: Play, pause: Pause, resume: PlayCircle, search: MagnifyingGlass, check: Check, x: X, info: Info, alert: WarningCircle,
  film: FilmSlate, tv: Television, sparkle: Sparkle, plus: Plus, trash: Trash, refresh: ArrowClockwise, restart: ArrowCounterClockwise, eye: Eye,
  loader: CircleNotch, database: GoogleDriveLogo, arrow: ArrowRight, back: ArrowLeft, video: VideoCamera, download: DownloadSimple, more: DotsThree,
  cloud: Cloud, layers: Stack, external: ArrowSquareOut, chevron: CaretDown, next: CaretRight, sound: SpeakerHigh, mute: SpeakerSlash,
  trailer: MonitorPlay, expand: CornersOut, shuffle: Shuffle, library: SidebarSimple, star: Star, youtube: YoutubeLogo,
};
const SOLID = new Set(["play", "pause", "star"]);
const HEAVY = new Set(["check", "x", "plus", "more", "back", "arrow", "chevron", "next", "loader"]);

export function Icon({ name, size = 18, className, solid }: { name: string; size?: number; className?: string; solid?: boolean }) {
  const G = ICONS[name] ?? Info;
  return <G size={size} className={className} aria-hidden="true" weight={solid || SOLID.has(name) ? "fill" : HEAVY.has(name) ? "bold" : "regular"} />;
}
