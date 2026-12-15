import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import type { PerspectiveCamera } from "three";

/** 画布可能先于场景被移出文档，清理时必须使用注册时的根节点。 */
export function createSceneControls(camera: PerspectiveCamera, canvas: HTMLCanvasElement) {
  const root = canvas.getRootNode();
  const controls = new OrbitControls(camera, canvas);
  // Three r185 的 disconnect 会重新查询根节点，也没有清理按住 Ctrl 时临时注册的 keyup。
  // 只补清理本实例的两个回调，标准资源仍由 OrbitControls.dispose 释放。
  const listeners = controls as OrbitControls & {
    _interceptControlDown?: EventListener;
    _interceptControlUp?: EventListener;
  };
  let disposed = false;
  function dispose() {
    if (disposed) return;
    disposed = true;
    controls.dispose();
    if (listeners._interceptControlDown) root.removeEventListener("keydown", listeners._interceptControlDown, true);
    if (listeners._interceptControlUp) root.removeEventListener("keyup", listeners._interceptControlUp, true);
  }
  return { controls, dispose };
}
