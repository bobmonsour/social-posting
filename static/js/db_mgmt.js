(function() {
    function escapeHtml(str) {
        var div = document.createElement('div');
        div.textContent = str;
        return div.innerHTML;
    }

    function renderCommits(commits, containerId) {
        var container = document.getElementById(containerId);
        if (!commits || commits.length === 0) {
            container.textContent = 'No commits found.';
            return;
        }
        var html = '';
        for (var i = 0; i < commits.length; i++) {
            var c = commits[i];
            html += '<div class="dbmgmt-commit">';
            html += '<div class="dbmgmt-commit-header">';
            html += '<a href="' + escapeHtml(c.url) + '" target="_blank" rel="noopener">' + escapeHtml(c.sha) + '</a>';
            html += '<span>' + escapeHtml(c.date) + '</span>';
            html += '</div>';
            if (c.added && c.added.length > 0) {
                html += '<ul>';
                for (var j = 0; j < c.added.length; j++) {
                    html += '<li>' + escapeHtml(c.added[j]) + '</li>';
                }
                html += '</ul>';
            } else {
                html += '<p class="dbmgmt-no-entries">No entries added</p>';
            }
            html += '</div>';
        }
        container.innerHTML = html;
    }

    fetch('/db-mgmt/commits')
        .then(function(res) { return res.json(); })
        .then(function(data) {
            renderCommits(data.bundledb, 'bundledb-commits');
            renderCommits(data.showcase, 'showcase-commits');
        })
        .catch(function() {
            document.getElementById('bundledb-commits').textContent = 'Failed to load commits.';
            document.getElementById('showcase-commits').textContent = 'Failed to load commits.';
        });

    // ===== Showcase Link Check =====
    var btnLinkCheck = document.getElementById('btn-link-check');
    var btnLinkReport = document.getElementById('btn-link-report');
    var linkProgress = document.getElementById('link-check-progress');
    var linkPollTimer = null;
    var btnLinkReset = document.getElementById('btn-link-reset');
    var linkResetMsg = document.getElementById('link-reset-msg');
    var linkResetModal = document.getElementById('link-reset-modal');

    function fmt(n) { return Number(n || 0).toLocaleString(); }

    function setLinkCheckRunning(running) {
        btnLinkCheck.disabled = running;
        if (btnLinkReset) btnLinkReset.disabled = running;
        if (btnLinkReport) {
            btnLinkReport.classList.toggle('is-disabled', running);
            if (running) {
                btnLinkReport.setAttribute('aria-disabled', 'true');
            } else {
                btnLinkReport.removeAttribute('aria-disabled');
            }
        }
    }

    function renderLinkCheckState(state) {
        linkProgress.classList.remove('is-error');
        if (state.running) {
            if (!state.total) {
                linkProgress.textContent = 'Starting...';
            } else if (state.phase === 'recheck') {
                linkProgress.textContent = 'Rechecking ' + fmt(state.done) + ' of ' + fmt(state.total) + ' failures';
            } else if (state.phase === 'generator') {
                linkProgress.textContent = 'Reading generator tags: ' + fmt(state.done) + ' of ' + fmt(state.total) + ' offsite redirects';
            } else {
                linkProgress.textContent = fmt(state.done) + ' of ' + fmt(state.total) + ' sites tested';
            }
        } else if (state.error) {
            linkProgress.textContent = 'Check failed: ' + state.error;
            linkProgress.classList.add('is-error');
        } else if (state.summary) {
            var s = state.summary;
            linkProgress.textContent = 'Done: ' + fmt(s.ok) + ' ok, ' + fmt(s.dead) + ' dead, ' +
                fmt(s.failing) + ' failing, ' + fmt(s.review) + ' offsite, ' + fmt(s.blocked) + ' blocked';
        }
        if (state.results_exist) {
            if (btnLinkReport) btnLinkReport.style.display = '';
            if (btnLinkReset) btnLinkReset.style.display = '';
            linkResetMsg.textContent = '';
        }
    }

    function pollLinkCheck() {
        fetch('/db-mgmt/link-check/status')
            .then(function(res) { return res.json(); })
            .then(function(state) {
                renderLinkCheckState(state);
                setLinkCheckRunning(state.running);
                if (state.running) {
                    linkPollTimer = setTimeout(pollLinkCheck, 1000);
                }
            })
            .catch(function() {
                // App restarted or unreachable: stop polling, let the user retry.
                linkProgress.textContent = 'Lost contact with the link check';
                linkProgress.classList.add('is-error');
                setLinkCheckRunning(false);
            });
    }

    if (btnLinkReport) {
        btnLinkReport.addEventListener('click', function(e) {
            if (btnLinkReport.classList.contains('is-disabled')) e.preventDefault();
        });
    }

    if (btnLinkCheck) {
        btnLinkCheck.addEventListener('click', function() {
            setLinkCheckRunning(true);
            linkProgress.textContent = 'Starting...';
            fetch('/db-mgmt/link-check', { method: 'POST' })
                .then(function(res) { return res.json().then(function(data) { return { ok: res.ok, status: res.status, data: data }; }); })
                .then(function(result) {
                    // 409 means a check is already running: just follow it.
                    if (!result.ok && result.status !== 409) {
                        linkProgress.textContent = result.data.error || 'Could not start the link check';
                        linkProgress.classList.add('is-error');
                        setLinkCheckRunning(false);
                        return;
                    }
                    clearTimeout(linkPollTimer);
                    pollLinkCheck();
                })
                .catch(function(err) {
                    linkProgress.textContent = 'Error: ' + err.message;
                    linkProgress.classList.add('is-error');
                    setLinkCheckRunning(false);
                });
        });

        // A check started earlier (or in another tab) is still running: pick it up.
        if (btnLinkCheck.dataset.running === 'true') pollLinkCheck();
    }

    if (btnLinkReset) {
        var resetOk = document.getElementById('link-reset-ok');
        var resetCancel = document.getElementById('link-reset-cancel');

        function closeResetModal() { linkResetModal.style.display = 'none'; }

        btnLinkReset.addEventListener('click', function() {
            linkResetModal.style.display = 'flex';
            resetCancel.focus();
        });
        resetCancel.addEventListener('click', closeResetModal);
        document.addEventListener('keydown', function(e) {
            if (e.key === 'Escape' && linkResetModal.style.display !== 'none') closeResetModal();
        });

        resetOk.addEventListener('click', function() {
            closeResetModal();
            btnLinkReset.disabled = true;
            fetch('/db-mgmt/link-check/reset', { method: 'POST' })
                .then(function(res) { return res.json().then(function(data) { return { ok: res.ok, data: data }; }); })
                .then(function(result) {
                    linkResetMsg.classList.remove('is-error');
                    if (!result.ok) {
                        linkResetMsg.textContent = result.data.error || 'Reset failed';
                        linkResetMsg.classList.add('is-error');
                        btnLinkReset.disabled = false;
                        return;
                    }
                    btnLinkReset.style.display = 'none';
                    btnLinkReset.disabled = false;
                    if (btnLinkReport) btnLinkReport.style.display = 'none';
                    linkProgress.classList.remove('is-error');
                    // Shown in the check row, since the reset row is now hidden.
                    linkProgress.textContent = 'History cleared. The next check runs as if it were the first.';
                })
                .catch(function(err) {
                    linkResetMsg.textContent = 'Reset failed: ' + err.message;
                    linkResetMsg.classList.add('is-error');
                    btnLinkReset.disabled = false;
                });
        });
    }

    // ===== Unused image scan (read-only) =====
    var btnAssetScan = document.getElementById('btn-asset-scan');
    var assetSummary = document.getElementById('asset-scan-summary');
    var assetResults = document.getElementById('asset-scan-results');

    if (btnAssetScan) {
        btnAssetScan.addEventListener('click', function() {
            btnAssetScan.disabled = true;
            assetSummary.classList.remove('is-error');
            assetSummary.textContent = 'Scanning...';
            assetResults.style.display = 'none';
            assetResults.innerHTML = '';
            fetch('/db-mgmt/asset-scan')
                .then(function(res) { return res.json().then(function(data) { return { ok: res.ok, data: data }; }); })
                .then(function(result) {
                    if (!result.ok) {
                        assetSummary.textContent = result.data.error || 'Scan failed';
                        assetSummary.classList.add('is-error');
                        return;
                    }
                    var d = result.data;
                    var when = new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
                    if (d.total_images === 0) {
                        assetSummary.textContent = 'No unused images (scanned ' + when + ')';
                        return;
                    }
                    assetSummary.textContent = d.total_images + ' unused image' + (d.total_images === 1 ? '' : 's') +
                        ', ' + d.total_copies + ' cop' + (d.total_copies === 1 ? 'y' : 'ies') + ' (scanned ' + when + ')';
                    var html = '';
                    d.images.forEach(function(img) {
                        html += '<details class="assetscan-item"><summary>' +
                            '<span class="linkreport-cat">' + escapeHtml(img.kind) + '</span> ' +
                            escapeHtml(img.filename) + ' <span class="assetscan-count">' + img.paths.length +
                            (img.paths.length === 1 ? ' copy' : ' copies') + '</span></summary><ul>';
                        img.paths.forEach(function(p) { html += '<li>' + escapeHtml(p) + '</li>'; });
                        html += '</ul></details>';
                    });
                    html += '<p class="assetscan-hint">Nothing was deleted. To remove: ' +
                        '<code>python -m services.entry_assets --delete KIND:FILENAME ...</code></p>';
                    assetResults.innerHTML = html;
                    assetResults.style.display = '';
                })
                .catch(function(err) {
                    assetSummary.textContent = 'Scan failed: ' + err.message;
                    assetSummary.classList.add('is-error');
                })
                .finally(function() {
                    btnAssetScan.disabled = false;
                });
        });
    }

    // ===== SveltiaCMS Check =====
    var sveltiacmsSites = [];
    var deletedIndices = {};
    var btnCheck = document.getElementById('btn-sveltiacms-check');
    var modal = document.getElementById('sveltiacms-modal');
    var siteList = document.getElementById('sveltiacms-site-list');
    var selectAll = document.getElementById('sveltiacms-select-all');
    var btnCancel = document.getElementById('sveltiacms-cancel');
    var btnSave = document.getElementById('sveltiacms-save');

    if (btnCheck) {
        btnCheck.addEventListener('click', function() {
            btnCheck.disabled = true;
            btnCheck.textContent = 'Checking...';

            fetch('/db-mgmt/sveltiacms-check', { method: 'POST' })
                .then(function(res) { return res.json().then(function(data) { return { ok: res.ok, data: data }; }); })
                .then(function(result) {
                    if (!result.ok) {
                        showInlineMessage(result.data.error || 'Check failed', true);
                        return;
                    }
                    sveltiacmsSites = result.data.sites || [];
                    var staleSkipped = result.data.stale_skipped || 0;
                    if (staleSkipped > 0) updateNextSiteButton(result.data.queue_remaining || 0);
                    if (sveltiacmsSites.length === 0) {
                        var msg = 'No new Eleventy sites found';
                        if (staleSkipped > 0) {
                            msg += '; removed ' + staleSkipped + ' already-added site' +
                                (staleSkipped === 1 ? '' : 's') + ' from the queue';
                        }
                        showInlineMessage(msg, false);
                        return;
                    }
                    renderSiteList();
                    selectAll.checked = true;
                    modal.style.display = 'flex';
                })
                .catch(function(err) {
                    showInlineMessage('Error: ' + err.message, true);
                })
                .finally(function() {
                    btnCheck.disabled = false;
                    btnCheck.textContent = 'Check SveltiaCMS';
                });
        });
    }

    function updateNextSiteButton(remaining) {
        var btnNext = document.getElementById('btn-sveltiacms-next');
        if (!btnNext) return;
        if (remaining > 0) {
            btnNext.textContent = 'Add Next Site (' + remaining + ')';
        } else {
            btnNext.remove();
        }
    }

    function showInlineMessage(msg, isError) {
        var existing = document.getElementById('sveltiacms-inline-msg');
        if (existing) existing.remove();
        var el = document.createElement('span');
        el.id = 'sveltiacms-inline-msg';
        el.style.marginLeft = '0.75rem';
        el.style.fontSize = '0.85rem';
        el.style.fontWeight = '600';
        el.style.color = isError ? '#c62828' : 'var(--pico-muted-color)';
        el.textContent = msg;
        btnCheck.parentNode.appendChild(el);
        setTimeout(function() { el.remove(); }, 5000);
    }

    function renderSiteList() {
        deletedIndices = {};
        var html = '';
        for (var i = 0; i < sveltiacmsSites.length; i++) {
            var site = sveltiacmsSites[i];
            html += '<div class="sveltiacms-site-row" data-row="' + i + '" style="display: flex; align-items: flex-start; gap: 0.5rem;">';
            html += '<label style="display: flex; align-items: flex-start; gap: 0.5rem; margin-bottom: 0; cursor: pointer; flex: 1;">';
            html += '<input type="checkbox" class="sveltiacms-cb" data-index="' + i + '" checked style="margin: 0.2rem 0 0 0; flex-shrink: 0;">';
            html += '<span>';
            html += '<a href="' + escapeHtml(site.url) + '" target="_blank" rel="noopener" style="font-weight: 600;">' + escapeHtml(site.name) + '</a>';
            if (site.description) {
                html += '<br><span style="font-size: 0.85rem; color: var(--pico-muted-color);">' + escapeHtml(site.description) + '</span>';
            }
            html += '</span>';
            html += '</label>';
            html += '<button type="button" class="sveltiacms-delete" data-index="' + i + '" title="Delete &mdash; won\'t reappear on future checks" style="flex-shrink: 0; background: none; border: none; color: #c62828; cursor: pointer; font-size: 1.2rem; line-height: 1; padding: 0 0.3rem; width: auto; margin: 0;">&times;</button>';
            html += '</div>';
        }
        siteList.innerHTML = html;

        var dels = siteList.querySelectorAll('.sveltiacms-delete');
        for (var j = 0; j < dels.length; j++) {
            dels[j].addEventListener('click', function() {
                var idx = parseInt(this.dataset.index);
                deletedIndices[idx] = true;
                var row = siteList.querySelector('.sveltiacms-site-row[data-row="' + idx + '"]');
                if (row) { row.remove(); }
            });
        }
    }

    if (selectAll) {
        selectAll.addEventListener('change', function() {
            var cbs = siteList.querySelectorAll('.sveltiacms-cb');
            for (var i = 0; i < cbs.length; i++) {
                cbs[i].checked = selectAll.checked;
            }
        });
    }

    if (btnCancel) {
        btnCancel.addEventListener('click', function() {
            modal.style.display = 'none';
        });
    }

    if (btnSave) {
        btnSave.addEventListener('click', function() {
            var selected = [];
            var skipped = [];
            for (var i = 0; i < sveltiacmsSites.length; i++) {
                var site = sveltiacmsSites[i];
                if (deletedIndices[i]) {
                    // Deleted: keep only a lightweight skip record so it
                    // never reappears on a future check.
                    skipped.push({ url: site.url, skip: true });
                    continue;
                }
                var cb = siteList.querySelector('.sveltiacms-cb[data-index="' + i + '"]');
                if (cb && cb.checked) {
                    selected.push(site);
                } else {
                    skipped.push(Object.assign({}, site, { skip: true }));
                }
            }
            if (selected.length === 0 && skipped.length === 0) {
                modal.style.display = 'none';
                return;
            }

            btnSave.disabled = true;
            btnSave.textContent = 'Saving...';

            fetch('/db-mgmt/sveltiacms-save', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ sites: selected.concat(skipped) })
            })
                .then(function(res) { return res.json(); })
                .then(function(data) {
                    if (data.ok) {
                        window.location.reload();
                    } else {
                        showInlineMessage('Save failed: ' + (data.error || 'Unknown error'), true);
                        modal.style.display = 'none';
                    }
                })
                .catch(function(err) {
                    showInlineMessage('Save failed: ' + err.message, true);
                    modal.style.display = 'none';
                })
                .finally(function() {
                    btnSave.disabled = false;
                    btnSave.textContent = 'Save Sites';
                });
        });
    }
})();
