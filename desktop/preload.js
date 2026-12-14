'use strict';

// 与 frontend/src/views/windowBridge.js 的契约保持一致，只暴露这三个方法。
const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('okeShell', {
  minimize: () => ipcRenderer.send('window:minimize'),
  toggleMaximize: () => ipcRenderer.send('window:toggle-maximize'),
  close: () => ipcRenderer.send('window:close'),
});
