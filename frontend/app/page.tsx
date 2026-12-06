import { Receiver } from "./receiver";
import { existsSync } from "node:fs";
import path from "node:path";

const officialMotion: Record<string, string> = {
  IDLE: "待机_5秒_320x320_20fps_透明.gif",
  EXPLORING: "晃悠_320x320_3秒_20fps_透明.gif",
  WAITING_FOR_USER: "打招呼_4秒_320x320_20fps_透明.gif",
  RESTING: "瞌睡_5秒_320x320_20fps_透明.gif",
  WORKING_OR_READING: "电脑_6秒_320x320_20fps_透明.gif",
  TRAINING_OR_HAPPY: "运球_4秒_320x320_20fps_透明.gif",
};

export default function Home() {
  const animations = Object.fromEntries(Object.entries(officialMotion).filter(([, file]) =>
    existsSync(path.join(process.cwd(), "public", "kanshan", file))));
  return <Receiver animations={animations}/>;
}
