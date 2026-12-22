'use strict';

// What is special to this repository. release.cjs does the rest. See docs/releasing.md.

module.exports = {
  branch: 'main',
  versionFile: '.claude-plugin/plugin.json',
  readVersion: text => JSON.parse(text).version,
  versions: read => ({
    'README.md download link': read('README.md').match(/\/backtick-check-hook-([\d.]+)\.zip/)?.[1],
    'CHANGELOG.md': read('CHANGELOG.md').match(/^## \[?v?(\d+\.\d+\.\d+)/m)?.[1],
  }),
  checks: [{ workflow: 'check.yml' }],
  wait: 60,
  titleInBody: false,
  assets: v => [`backtick-check-hook-${v}.zip`],
  build({ out, version, run }) {
    run('git', ['-c', 'core.autocrlf=false', 'archive', '--format=zip', '--prefix=backtick-check-hook/',
      '-o', `${out}/backtick-check-hook-${version}.zip`, 'HEAD']);
  },
  baseline: { tag: 'v0.3.0' },
};
