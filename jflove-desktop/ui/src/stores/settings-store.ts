/**
 * 设置状态管理
 */

import { create } from 'zustand';
import {
  getNotesDiskId, setNotesDiskId,
  getNotesPath, setNotesPath,
} from '../utils/session';

interface SettingsState {
  notesDiskId: number | null;
  notesPath: string;

  setNotesDiskId: (diskId: number | null) => void;
  setNotesPath: (path: string) => void;
}

export const useSettingsStore = create<SettingsState>((set) => ({
  notesDiskId: getNotesDiskId(),
  notesPath: getNotesPath(),

  setNotesDiskId: (diskId) => {
    setNotesDiskId(diskId);
    set({ notesDiskId: diskId });
  },

  setNotesPath: (path) => {
    setNotesPath(path);
    set({ notesPath: path });
  },
}));
