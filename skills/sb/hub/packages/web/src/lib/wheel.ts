/**
 * A graph zooms on the wheel only while Ctrl or Cmd is held (ticket 158): a plain wheel over it scrolls the page. A
 * trackpad pinch still zooms. The props for one <ReactFlow>: preventScrolling follows the key because React Flow lets
 * a wheel through to its zoom, with scrolling allowed, only when it carries Ctrl, never Cmd.
 */
import { useKeyPress } from "@xyflow/react";

const KEYS = ["Meta", "Control"];

export function useWheelZoom(): { zoomOnScroll: false; zoomActivationKeyCode: string[]; preventScrolling: boolean } {
  const held = useKeyPress(KEYS);
  return { zoomOnScroll: false, zoomActivationKeyCode: KEYS, preventScrolling: held };
}
