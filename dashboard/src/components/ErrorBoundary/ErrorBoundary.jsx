import React from 'react';

const sameKeys = (a = [], b = []) => a.length === b.length && a.every((key, i) => Object.is(key, b[i]));

/**
 * Keeps a render error inside one part of the app and shows `fallback` (default: nothing) in its
 * place. Tries the part again once each time one of `resetKeys` changes, so an odd event does not
 * hide the good ones after it. Without `resetKeys` it stays stopped until the page is reloaded.
 * `onStoppedChange(name, stopped)` tells the parent. It never reloads the page by itself.
 */
export default class ErrorBoundary extends React.Component {
  state = { stopped: false };

  static getDerivedStateFromError() {
    return { stopped: true };
  }

  componentDidMount() {
    if (this.state.stopped) this.report(true);
  }

  componentDidUpdate(prevProps, prevState) {
    const { stopped } = this.state;
    if (stopped !== prevState.stopped) {
      this.report(stopped);
    } else if (stopped && !sameKeys(prevProps.resetKeys, this.props.resetKeys)) {
      // A try that fails ends here again with the same keys, so it is not repeated.
      this.setState({ stopped: false });
    }
  }

  componentDidCatch(error, info) {
    console.error(`UI_PART_STOPPED: ${this.props.name}`, error, info.componentStack);
  }

  componentWillUnmount() {
    if (this.state.stopped) this.report(false);
  }

  report(stopped) {
    this.props.onStoppedChange?.(this.props.name, stopped);
  }

  render() {
    if (this.state.stopped) return this.props.fallback ?? null;
    return this.props.children;
  }
}
