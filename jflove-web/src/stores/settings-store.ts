/**
 * 设置状态管理
 */

import { create } from 'zustand';
import {
  getLocalSessionMaxSeconds, setLocalSessionMaxSeconds,
  getNotesDiskId, setNotesDiskId,
  getNotesPath, setNotesPath,
} from '../utils/session';

interface SettingsState {
  localSessionMaxSeconds: number;
  notesDiskId: number | null;
  notesPath: string;

  setLocalSessionMaxSeconds: (seconds: number) => void;
  setNotesDiskId: (diskId: number | null) => void;
  setNotesPath: (path: string) => void;
}

export const useSettingsStore = create<SettingsState>((set) => ({
  // 初值在模块加载时取（此时加密存储尚未预热），因此 main.tsx 预热后会调用
  // `hydrateSettingsFromStorage()` 把真实值写回（v1.11.2）。
  localSessionMaxSeconds: getLocalSessionMaxSeconds(),
  notesDiskId: getNotesDiskId(),
  notesPath: getNotesPath(),

  setLocalSessionMaxSeconds: (seconds) => {
    setLocalSessionMaxSeconds(seconds);
    set({ localSessionMaxSeconds: seconds });
  },

  setNotesDiskId: (diskId) => {
    setNotesDiskId(diskId);
    set({ notesDiskId: diskId });
  },

  setNotesPath: (path) => {
    setNotesPath(path);
    set({ notesPath: path });
  },
}));

/**
 * 从已预热的会话缓存恢复设置项（v1.11.2）。
 *
 * 背景：本 store 的初值在模块加载时取，而加密存储的解密是异步的
 * （`main.tsx` 在渲染前 `await hydrateSecretsFromStorage()`）。
 * 若不回填，用户每次打开都要重新选笔记目录 / 登录有效期。
 *
 * 必须在会话预热**之后**调用（见 `main.tsx`）。
 */
export function hydrateSettingsFromStorage(): void {
  useSettingsStore.setState({
    localSessionMaxSeconds: getLocalSessionMaxSeconds(),
    notesDiskId: getNotesDiskId(),
    notesPath: getNotesPath(),
  });
}
