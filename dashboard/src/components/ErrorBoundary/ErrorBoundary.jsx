import React from 'react';

/**
 * Keeps a render error inside one part of the app. Shows `fallback` (default: nothing)
 * in place of the part until the page is reloaded, and tells the parent through `onStopped(name)`.
 * It never reloads by itself: an error that returns would become a reload loop.
 */
export default class ErrorBoundary extends React.Component {
  state = { stopped: false };

  static getDerivedStateFromError() {
    return { stopped: true };
  }

  componentDidCatch(error, info) {
    console.error(`UI_PART_STOPPED: ${this.props.name}`, error, info.componentStack);
    this.props.onStopped?.(this.props.name);
  }

  render() {
    if (this.state.stopped) return this.props.fallback ?? null;
    return this.props.children;
  }
}
