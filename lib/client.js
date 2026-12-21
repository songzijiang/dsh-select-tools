/**
 * dsh-select-tools client 模块（浏览器侧，零外部依赖，仅 require('react')）。
 *
 * 职责：
 *   1. 在 DSH 侧栏注册「日历 · 待办 · 收藏」工作台（id: 'hub'）；
 *   2. 提供日历（月/列表）、待办、收藏（Markdown 预览/编辑）、联系人、冲突处理与极简设置；
 *   3. 轮询 /api/select-tools/reload-watch 承接桌面端「刷新 DSH 界面」指令。
 */
;(function () {
  if (typeof window === 'undefined' || !window.__ModuleLoader__ || typeof window.__ModuleLoader__.load !== 'function') {
    return
  }

  window.__ModuleLoader__.load({
    id: 'dsh-select-tools',
    factory: function (require) {
      var React = require('react')
      var h = React.createElement

      // 供 selftest.mjs 校验的常量（与 lib/reload-bridge.js 保持严格一致）
      var WATCH_PATH = '/api/select-tools/reload-watch'
      var POLL_MS = 1000

      var PANEL_ID = 'hub'
      var LOCALE_NS = 'dshSelectTools'
      // 侧栏条目的 label 由宿主当字面量显示（宿主自己传的是 `label: () => t(...)`），
      // 写 locale key 会把 'dshSelectTools.panel' 原样印在侧栏上。传函数以便跟随语言。
      var PANEL_LABELS = { zh: '日历 · 待办 · 收藏', en: 'Calendar · Todos · Favorites' }
      var API_ROUTE = '/api/select-tools/hub'
      var STYLE_ID = 'dsh-select-tools-hub-style'
      var STYLE_REV = '2.0.2-font-scale'
      var AUTO_REFRESH_MS = 10 * 60 * 1000
      var SIGNATURE_POLL_MS = 3000

      // 已保存密码的掩码显示：输入框里放 8 个零宽占位符（type=password 一律渲染成圆点），
      // 任何编辑都会把这些占位符清掉，确保掩码不会被当成新密码提交。
      var PWD_MASK_CHAR = '\u200b'
      var PWD_MASK = '\u200b\u200b\u200b\u200b\u200b\u200b\u200b\u200b'
      function stripPwdMask(v) {
        if (typeof v !== 'string' || !v) return ''
        if (v.indexOf(PWD_MASK_CHAR) === -1) return v
        return v.split(PWD_MASK_CHAR).join('')
      }

      var viewCache = {
        todos: null,
        favorites: null,
        calendar: null,
        contacts: null,
        obsidian: null,
        tab: 'calendar',
      }

      // ------------------------------------------------------------ 文案字典

      var TEXT = {
        zh: {
          panelTitle: '个人中心',
          tabCalendar: '日历',
          tabTodo: '待办',
          tabFavorite: '收藏',
          tabContact: '联系人',
          tabSettings: '设置',
          refresh: '刷新',
          back: '返回',
          save: '保存',
          saving: '保存中…',
          cancel: '取消',
          edit: '编辑',
          del: '删除',
          confirmDel: '再次点击确认删除',
          close: '关闭',
          loading: '加载中…',
          syncing: '同步中…',
          goSettings: '前往设置',
          configured: '已连接',
          notConfigured: '未配置',
          needPassword: '未填密码',
          cloudBadge: '云同步 · {dir}',
          localBadge: '本机 · {name}',
          localOnlyBadge: '仅本机 · 未配置云同步',
          conflictBadge: '{count} 个同步冲突',
          offlineBadge: '离线',
          syncErrBadge: '同步异常',
          allCalendars: '全部日历',

          // 日历
          today: '今天',
          monthView: '月',
          agendaView: '列表',
          newEvent: '新建日程',
          weekdays: ['日', '一', '二', '三', '四', '五', '六'],
          monthLabel: '{year} 年 {month} 月',
          dayLabel: '{month}月{day}日 · 周{wd}',
          allDay: '全天',
          noDayEvents: '当天暂无日程',
          upcoming: '接下来',
          noUpcoming: '近期暂无日程',
          noAgenda: '未来 30 天暂无日程',
          moreEvents: '+{count} 项',
          calNotReadyTitle: '尚未配置日历账号',
          calNotReadyDesc: '连接 CalDAV 服务后，可在此管理多日历日程与联系人生日。',
          eventNewTitle: '新建日程',
          eventEditTitle: '编辑日程',
          eventViewTitle: '日程详情',
          eventTitle: '标题',
          eventTitlePlaceholder: '输入日程标题',
          eventCalendar: '日历',
          eventAllDay: '全天日程',
          eventStart: '开始',
          eventEnd: '结束',
          eventLocation: '地点',
          eventLocationPlaceholder: '可选',
          eventDesc: '备注',
          eventDescPlaceholder: '可选',
          eventReadOnly: '该日历为只读日历，无法直接修改或删除。',
          eventEditBirthday: '编辑联系人生日',
          eventBirthdayLoading: '正在定位联系人…',
          eventTitleRequired: '标题不能为空',
          eventStartRequired: '开始时间不能为空',
          eventDateInvalid: '日期格式有误',
          eventEndBeforeStart: '结束时间不能早于开始时间',
          cacheFallback: '网络不可达，当前显示本地缓存',

          // 待办
          todoPlaceholder: '添加一条待办，回车保存…',
          todoAdd: '添加',
          todoOpen: '待办',
          todoDone: '已完成',
          todoEmpty: '暂无待办事项',
          todoNotReadyTitle: '尚未配置存储后端',
          todoNotReadyDesc: '配置 WebDAV 云同步或本机 Obsidian 库后，即可同步待办与收藏。',

          // 收藏
          favSearch: '搜索收藏…',
          favNew: '新建',
          favNewPlaceholder: '输入标题，回车创建…',
          favCreate: '创建',
          favEmpty: '暂无收藏',
          favEmptySearch: '未找到匹配的收藏',
          favSelectHint: '选择左侧条目查看或编辑',
          favUnsaved: '有未保存的修改',
          favDiscardPrompt: '有未保存的修改，再次点击放弃并切换',
          favImgFail: '图片加载失败：{src}',
          favImgBlocked: '已拦截外部图片：{src}',

          // 联系人
          contactSearch: '搜索姓名、电话、邮箱或备注…',
          contactNew: '新建联系人',
          contactEdit: '编辑联系人',
          contactBirthdayEdit: '编辑生日 / 纪念日',
          contactEmpty: '暂无联系人',
          contactEmptySearch: '未找到匹配的联系人',
          contactNotReadyTitle: '尚未配置联系人账号',
          contactNotReadyDesc: '配置 CalDAV / CardDAV 同源账号后，可在此管理联系人与生日。',
          contactName: '姓名',
          contactNamePlaceholder: '输入姓名',
          contactNameRequired: '姓名不能为空',
          contactBook: '地址簿',
          contactBirthday: '生日',
          contactDate: '日期',
          contactNoYear: '仅记月日（不限年份）',
          contactMonth: '{m} 月',
          contactDay: '{d} 日',
          contactPhones: '电话',
          contactPhonesPlaceholder: '多个号码可用换行或逗号分隔',
          contactEmails: '邮箱',
          contactEmailsPlaceholder: '多个邮箱可用换行或逗号分隔',
          contactNote: '备注',
          contactNotePlaceholder: '可选',
          contactReadOnly: '该地址簿为只读，无法修改或删除。',
          contactBdayRequired: '请填写日期',
          contactBdayInvalid: '日期无效，请检查月份和日期',
          contactBookEmpty: '当前账号下未发现可写地址簿',

          // 冲突
          conflictTitle: '同步冲突',
          conflictEmpty: '所有同步冲突已处理完毕',
          conflictRemote: '云端版本（当前主文件）',
          conflictLocal: '本地修改副本',
          conflictKeepRemote: '保留云端',
          conflictUseLocal: '用本地覆盖云端',
          conflictManual: '手动合并',
          conflictSaveMerged: '保存合并结果',
          conflictConfirmRemote: '确认放弃本地副本？',
          conflictConfirmLocal: '确认用本地版本覆盖？',
          conflictConfirmMerged: '确认提交合并内容？',
          conflictDone: '已处理，还剩 {count} 个冲突',
          conflictAllDone: '已全部处理完成',
          conflictMergedByServer: '上传时已与远端最新内容自动合并',
          conflictCopiedAgain: '远端同时有新改动，已重新生成冲突副本',
          conflictMissing: '文件不存在',
          conflictOversized: '文件过大（{size}），暂不支持在线对比',
          conflictBinary: '二进制文件，无法在线文本对比',
          conflictHostOutdated: '宿主插件版本较旧，请重启 DSH 后再试',

          // 设置
          settingsTitle: '配置与同步',
          secCaldav: '日历与联系人',
          secCaldavSub: 'CalDAV / CardDAV 账号',
          secStorage: '待办与收藏存储',
          secStorageSub: '选择云端 WebDAV 或本机 Obsidian',
          backendWebdav: '云端 WebDAV',
          backendObsidian: '本机 Obsidian',
          serverUrl: '服务地址',
          username: '用户名',
          password: '密码',
          passwordPlaceholder: '输入应用专用密码',
          passwordSavedPlaceholder: '已保存密码（留空则沿用）',
          saveConnect: '保存并连接',
          saveSettings: '保存设置',
          testConn: '测试连接',
          testing: '测试中…',
          clearPwd: '清除密码',
          confirmClearPwd: '再次点击清除',
          syncNow: '立即同步',
          viewConflicts: '处理冲突 ({count})',
          vaultSelect: 'Obsidian 库',
          vaultNone: '未检测到本机 Obsidian 库',
          vaultRescan: '重新扫描',
          advanced: '高级选项',
          remoteDir: '远端目录',
          todoFile: '待办文件名',
          favDir: '收藏目录名',
          pushDebounce: '自动上传延迟',
          ignoreTls: '忽略自签名 HTTPS 证书校验',
          lastSync: '上次同步：{time}',
          neverSync: '尚未同步',
          pendingPush: '{count} 项待上传',
          savedOk: '已保存并验证通过',
          savedLocalOk: '设置已保存',
          testOk: '连接正常',
          pwdCleared: '已清除保存的密码',
          syncOk: '同步完成',
          needUrlAndUser: '请填写完整的服务地址和用户名',
          debounceSec: '{n} 秒',
        },
        en: {
          panelTitle: 'Hub',
          tabCalendar: 'Calendar',
          tabTodo: 'Todos',
          tabFavorite: 'Favorites',
          tabContact: 'Contacts',
          tabSettings: 'Settings',
          refresh: 'Refresh',
          back: 'Back',
          save: 'Save',
          saving: 'Saving…',
          cancel: 'Cancel',
          edit: 'Edit',
          del: 'Delete',
          confirmDel: 'Click again to delete',
          close: 'Close',
          loading: 'Loading…',
          syncing: 'Syncing…',
          goSettings: 'Open Settings',
          configured: 'Connected',
          notConfigured: 'Not Set',
          needPassword: 'Password Needed',
          cloudBadge: 'Cloud · {dir}',
          localBadge: 'Local · {name}',
          localOnlyBadge: 'Local only · no cloud sync',
          conflictBadge: '{count} conflict(s)',
          offlineBadge: 'Offline',
          syncErrBadge: 'Sync error',
          allCalendars: 'All Calendars',

          today: 'Today',
          monthView: 'Month',
          agendaView: 'Agenda',
          newEvent: 'New Event',
          weekdays: ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'],
          monthLabel: '{year}-{month}',
          dayLabel: '{month}/{day} · {wd}',
          allDay: 'All day',
          noDayEvents: 'No events on this day',
          upcoming: 'Upcoming',
          noUpcoming: 'No upcoming events',
          noAgenda: 'No events in the next 30 days',
          moreEvents: '+{count} more',
          calNotReadyTitle: 'Calendar not configured',
          calNotReadyDesc: 'Connect a CalDAV server to view and manage events and birthdays.',
          eventNewTitle: 'New Event',
          eventEditTitle: 'Edit Event',
          eventViewTitle: 'Event Details',
          eventTitle: 'Title',
          eventTitlePlaceholder: 'Event title',
          eventCalendar: 'Calendar',
          eventAllDay: 'All-day event',
          eventStart: 'Start',
          eventEnd: 'End',
          eventLocation: 'Location',
          eventLocationPlaceholder: 'Optional',
          eventDesc: 'Notes',
          eventDescPlaceholder: 'Optional',
          eventReadOnly: 'This calendar is read-only.',
          eventEditBirthday: 'Edit Contact Birthday',
          eventBirthdayLoading: 'Finding contact…',
          eventTitleRequired: 'Title is required',
          eventStartRequired: 'Start time is required',
          eventDateInvalid: 'Invalid date format',
          eventEndBeforeStart: 'End time must be after start time',
          cacheFallback: 'Offline: showing cached calendar data',

          todoPlaceholder: 'Add a todo and press Enter…',
          todoAdd: 'Add',
          todoOpen: 'Open',
          todoDone: 'Completed',
          todoEmpty: 'No todos yet',
          todoNotReadyTitle: 'Storage not configured',
          todoNotReadyDesc: 'Configure WebDAV or a local Obsidian vault to sync todos and favorites.',

          favSearch: 'Search favorites…',
          favNew: 'New',
          favNewPlaceholder: 'Title, press Enter…',
          favCreate: 'Create',
          favEmpty: 'No favorites yet',
          favEmptySearch: 'No matching favorites',
          favSelectHint: 'Select an item to preview or edit',
          favUnsaved: 'Unsaved changes',
          favDiscardPrompt: 'Unsaved changes — click again to discard',
          favImgFail: 'Image failed: {src}',
          favImgBlocked: 'Blocked external image: {src}',

          contactSearch: 'Search name, phone, email or note…',
          contactNew: 'New Contact',
          contactEdit: 'Edit Contact',
          contactBirthdayEdit: 'Edit Birthday / Anniversary',
          contactEmpty: 'No contacts yet',
          contactEmptySearch: 'No matching contacts',
          contactNotReadyTitle: 'Contacts not configured',
          contactNotReadyDesc: 'Connect a CalDAV / CardDAV account to manage contacts.',
          contactName: 'Name',
          contactNamePlaceholder: 'Full name',
          contactNameRequired: 'Name is required',
          contactBook: 'Address Book',
          contactBirthday: 'Birthday',
          contactDate: 'Date',
          contactNoYear: 'Month & day only',
          contactMonth: 'Month {m}',
          contactDay: 'Day {d}',
          contactPhones: 'Phones',
          contactPhonesPlaceholder: 'Separate by newline or comma',
          contactEmails: 'Emails',
          contactEmailsPlaceholder: 'Separate by newline or comma',
          contactNote: 'Notes',
          contactNotePlaceholder: 'Optional',
          contactReadOnly: 'This address book is read-only.',
          contactBdayRequired: 'Date is required',
          contactBdayInvalid: 'Invalid date',
          contactBookEmpty: 'No writable address book found',

          conflictTitle: 'Sync Conflicts',
          conflictEmpty: 'All conflicts resolved',
          conflictRemote: 'Cloud Version (Main)',
          conflictLocal: 'Local Copy',
          conflictKeepRemote: 'Keep Cloud',
          conflictUseLocal: 'Use Local',
          conflictManual: 'Merge Manually',
          conflictSaveMerged: 'Save Merged',
          conflictConfirmRemote: 'Discard local copy?',
          conflictConfirmLocal: 'Overwrite cloud with local?',
          conflictConfirmMerged: 'Save merged content?',
          conflictDone: 'Resolved, {count} left',
          conflictAllDone: 'All conflicts resolved',
          conflictMergedByServer: 'Auto-merged with remote changes',
          conflictCopiedAgain: 'Remote changed again; new conflict copy created',
          conflictMissing: 'File missing',
          conflictOversized: 'File too large ({size}) to preview',
          conflictBinary: 'Binary file cannot be diffed',
          conflictHostOutdated: 'Host plugin outdated; please restart DSH',

          settingsTitle: 'Settings',
          secCaldav: 'Calendar & Contacts',
          secCaldavSub: 'CalDAV / CardDAV account',
          secStorage: 'Todos & Favorites Storage',
          secStorageSub: 'WebDAV cloud sync or local Obsidian vault',
          backendWebdav: 'WebDAV Cloud',
          backendObsidian: 'Local Obsidian',
          serverUrl: 'Server URL',
          username: 'Username',
          password: 'Password',
          passwordPlaceholder: 'App password',
          passwordSavedPlaceholder: 'Saved (leave blank to keep)',
          saveConnect: 'Save & Connect',
          saveSettings: 'Save Settings',
          testConn: 'Test',
          testing: 'Testing…',
          clearPwd: 'Clear Password',
          confirmClearPwd: 'Click to clear',
          syncNow: 'Sync Now',
          viewConflicts: 'Resolve Conflicts ({count})',
          vaultSelect: 'Obsidian Vault',
          vaultNone: 'No local Obsidian vaults detected',
          vaultRescan: 'Rescan',
          advanced: 'Advanced Options',
          remoteDir: 'Remote Folder',
          todoFile: 'Todo File',
          favDir: 'Favorites Folder',
          pushDebounce: 'Auto-push Delay',
          ignoreTls: 'Allow self-signed HTTPS certificates',
          lastSync: 'Last sync: {time}',
          neverSync: 'Never synced',
          pendingPush: '{count} pending',
          savedOk: 'Saved and verified',
          savedLocalOk: 'Settings saved',
          testOk: 'Connection verified',
          pwdCleared: 'Password cleared',
          syncOk: 'Sync completed',
          needUrlAndUser: 'Server URL and username are required',
          debounceSec: '{n}s',
        },
      }

      function currentLang() {
        var lang = ''
        try {
          lang = (document && document.documentElement && document.documentElement.lang) || (navigator && navigator.language) || ''
        } catch (_e) {}
        return /^en\b/i.test(lang) ? 'en' : 'zh'
      }

      function t(key, params) {
        var dict = TEXT[currentLang()] || TEXT.zh
        var val = dict[key] !== undefined ? dict[key] : TEXT.zh[key]
        if (Array.isArray(val)) return val
        var out = String(val !== undefined ? val : key)
        if (params) {
          Object.keys(params).forEach(function (k) {
            out = out.replace(new RegExp('\\{' + k + '\\}', 'g'), String(params[k]))
          })
        }
        return out
      }

      function errorText(err) {
        if (!err) return 'Unknown error'
        return String(err.message || err)
      }

      // ------------------------------------------------------------ API 通信

      var authToken = null
      var authPromise = null

      function injectedToken() {
        try {
          var tok = typeof globalThis !== 'undefined' ? globalThis.__DSH_SELECT_TOOLS_TOKEN__ : null
          return typeof tok === 'string' && tok.length >= 16 ? tok : null
        } catch (_e) {
          return null
        }
      }

      function fetchToken(force) {
        if (!force && authToken) return Promise.resolve(authToken)
        if (!force) {
          var pre = injectedToken()
          if (pre) {
            authToken = pre
            return Promise.resolve(pre)
          }
        }
        if (authPromise) return authPromise
        authPromise = fetch(API_ROUTE, {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'content-type': 'application/json' },
          body: JSON.stringify({ action: 'auth' }),
        })
          .then(function (r) {
            return r.json()
          })
          .then(function (d) {
            authPromise = null
            if (!d || !d.ok || !d.token) throw new Error((d && d.error) || 'Auth failed')
            authToken = d.token
            return authToken
          })
          .catch(function (e) {
            authPromise = null
            throw e
          })
        return authPromise
      }

      function api(domain, action, payload) {
        function send(tok, retried) {
          return fetch(API_ROUTE, {
            method: 'POST',
            credentials: 'same-origin',
            headers: {
              'content-type': 'application/json',
              'x-hub-token': tok,
            },
            body: JSON.stringify(Object.assign({ domain: domain, action: action }, payload || {})),
          }).then(function (r) {
            if (r.status === 401 && !retried) {
              authToken = null
              return fetchToken(true).then(function (nextTok) {
                return send(nextTok, true)
              })
            }
            return r.json().then(function (d) {
              if (!d || d.ok === false) {
                var e = new Error((d && d.error) || 'Request failed (' + r.status + ')')
                e.payload = d
                throw e
              }
              return d
            })
          })
        }
        return fetchToken(false).then(function (tok) {
          return send(tok, false)
        })
      }

      function sameOrPrev(prev, next) {
        try {
          return JSON.stringify(prev) === JSON.stringify(next) ? prev : next
        } catch (_e) {
          return next
        }
      }

      // ------------------------------------------------------------ 日期与通用工具

      function pad2(n) {
        return n < 10 ? '0' + n : String(n)
      }

      function startOfDay(d) {
        return new Date(d.getFullYear(), d.getMonth(), d.getDate())
      }

      function addDays(d, n) {
        return new Date(d.getFullYear(), d.getMonth(), d.getDate() + n)
      }

      function startOfMonth(d) {
        return new Date(d.getFullYear(), d.getMonth(), 1)
      }

      function addMonths(d, n) {
        return new Date(d.getFullYear(), d.getMonth() + n, 1)
      }

      function dayKey(d) {
        return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate())
      }

      function sameDay(a, b) {
        return a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate()
      }

      function monthGridRange(cursor) {
        var ms = startOfMonth(cursor)
        var gs = addDays(ms, -ms.getDay())
        return { start: gs, end: addDays(gs, 42) }
      }

      function rangeKeyOf(r) {
        return dayKey(r.start) + '~' + dayKey(r.end)
      }

      function toDateInput(d) {
        return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate())
      }

      function toDateTimeInput(d) {
        return toDateInput(d) + 'T' + pad2(d.getHours()) + ':' + pad2(d.getMinutes())
      }

      function formatTimeHM(ms) {
        var d = new Date(ms)
        return pad2(d.getHours()) + ':' + pad2(d.getMinutes())
      }

      function formatShortStamp(ms) {
        if (!ms) return ''
        var d = new Date(ms)
        return pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) + ' ' + pad2(d.getHours()) + ':' + pad2(d.getMinutes())
      }

      function eventDays(ev) {
        var out = []
        if (!ev || ev.start == null) return out
        var s = startOfDay(new Date(ev.start))
        var endMs = ev.end != null ? ev.end : ev.start
        var e = ev.allDay ? startOfDay(new Date(Math.max(ev.start, endMs - 1))) : startOfDay(new Date(endMs))
        if (e < s) e = s
        var cur = s
        var guard = 0
        while (cur <= e && guard < 60) {
          out.push(dayKey(cur))
          cur = addDays(cur, 1)
          guard++
        }
        return out
      }

      function groupByDay(events) {
        var map = {}
        ;(events || []).forEach(function (ev) {
          eventDays(ev).forEach(function (k) {
            if (!map[k]) map[k] = []
            map[k].push(ev)
          })
        })
        Object.keys(map).forEach(function (k) {
          map[k].sort(function (a, b) {
            if (Boolean(a.allDay) !== Boolean(b.allDay)) return a.allDay ? -1 : 1
            return (a.start || 0) - (b.start || 0)
          })
        })
        return map
      }

      function daysInMonth(month, year) {
        var m = Number(month) || 1
        if (m === 2) {
          if (!year) return 29
          var y = Number(year)
          return (y % 4 === 0 && y % 100 !== 0) || y % 400 === 0 ? 29 : 28
        }
        return [4, 6, 9, 11].indexOf(m) >= 0 ? 30 : 31
      }

      function birthdayError(val) {
        var s = String(val || '').trim()
        if (!s) return null
        var mFull = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s)
        var mShort = /^--(\d{2})-(\d{2})$/.exec(s)
        var y = mFull ? Number(mFull[1]) : null
        var mo = mFull ? Number(mFull[2]) : mShort ? Number(mShort[1]) : 0
        var da = mFull ? Number(mFull[3]) : mShort ? Number(mShort[2]) : 0
        if (mo < 1 || mo > 12 || da < 1 || da > daysInMonth(mo, y)) {
          return t('contactBdayInvalid')
        }
        return null
      }

      function formatBirthday(val) {
        var s = String(val || '').trim()
        if (!s) return ''
        var m = /^--(\d{2})-(\d{2})$/.exec(s)
        if (m) return Number(m[1]) + '/' + Number(m[2])
        return s
      }

      function splitListText(text) {
        return String(text || '')
          .split(/[\n,，]+/)
          .map(function (s) {
            return s.trim()
          })
          .filter(Boolean)
      }

      function formatBytes(bytes) {
        var n = Number(bytes) || 0
        if (n >= 1024 * 1024) return (n / 1024 / 1024).toFixed(1) + ' MB'
        if (n >= 1024) return Math.round(n / 1024) + ' KB'
        return n + ' B'
      }

      /** 事件上的 calendar 现在是 { href, name, color, readOnly }；直接当文本渲染会抛 React #31。 */
      function calendarNameOf(ev) {
        var c = ev && ev.calendar
        if (c && typeof c === 'object') return String(c.name || c.href || '')
        return String(c || '')
      }

      function isBirthdayEvent(ev) {
        if (!ev) return false
        if (ev.isBirthday) return true
        var cal = calendarNameOf(ev)
        var uid = String(ev.uid || '')
        return /生日|birthday|纪念日|anniversary/i.test(cal) || /@contact-birthday|birthday/i.test(uid)
      }

      // ------------------------------------------------------------ SVG 图标

      function svgIcon(paths, size) {
        var s = size || 24
        return h(
          'svg',
          {
            width: s,
            height: s,
            viewBox: '0 0 24 24',
            fill: 'none',
            stroke: 'currentColor',
            strokeWidth: '1.75',
            strokeLinecap: 'round',
            strokeLinejoin: 'round',
            'aria-hidden': 'true',
          },
          paths,
        )
      }

      function PanelIcon(props) {
        // 尺寸必须跟宿主自带的侧栏图标（「自动化任务」那几个）一档：原来写死 27px，
        // 在侧栏面板列表里比旁边大一圈（2026-12-10 用户反馈「日历这个太大了」）。
        // 面板页头的品牌标记（42px 圆角块）单独传 size 放回来。
        var size = (props && props.size) || 18
        return svgIcon(
          [
            h('rect', { key: 'r', x: '3', y: '4', width: '18', height: '17', rx: '3' }),
            h('path', { key: 'h', d: 'M3 9.5h18' }),
            h('path', { key: 'p1', d: 'M8 2.5v3' }),
            h('path', { key: 'p2', d: 'M16 2.5v3' }),
            h('circle', { key: 'd1', cx: '8.5', cy: '14', r: '1.1', fill: 'currentColor', stroke: 'none' }),
            h('circle', { key: 'd2', cx: '12', cy: '14', r: '1.1', fill: 'currentColor', stroke: 'none' }),
            h('circle', { key: 'd3', cx: '15.5', cy: '14', r: '1.1', fill: 'currentColor', stroke: 'none' }),
          ],
          size,
        )
      }

      function IconRefresh(props) {
        return h(
          'span',
          { className: 'ph-spin-wrap' + (props && props.spin ? ' spinning' : '') },
          svgIcon(
            [
              h('path', { key: 'a', d: 'M20 11a8 8 0 1 0 2 5.3' }),
              h('path', { key: 'b', d: 'M20 4v7h-7' }),
            ],
            22.5,
          ),
        )
      }

      function IconSettings() {
        return svgIcon(
          [
            h('circle', { key: 'c', cx: '12', cy: '12', r: '3' }),
            h('path', {
              key: 'p',
              d: 'M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9c.26.6.85 1 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z',
            }),
          ],
          22.5,
        )
      }

      function IconPlus() {
        return svgIcon([h('path', { key: 'a', d: 'M12 5v14M5 12h14' })], 21)
      }

      function IconClose() {
        return svgIcon([h('path', { key: 'a', d: 'M18 6L6 18M6 6l12 12' })], 22.5)
      }

      function IconChevron(props) {
        var dir = (props && props.dir) || 'left'
        var d =
          dir === 'left'
            ? 'M15 18l-6-6 6-6'
            : dir === 'right'
              ? 'M9 18l6-6-6-6'
              : dir === 'down'
                ? 'M6 9l6 6 6-6'
                : 'M18 15l-6-6-6 6'
        return svgIcon([h('path', { key: 'a', d: d })], (props && props.size) || 21)
      }

      function IconSearch() {
        return svgIcon(
          [
            h('circle', { key: 'c', cx: '11', cy: '11', r: '7' }),
            h('path', { key: 'p', d: 'M20 20l-3.5-3.5' }),
          ],
          21,
        )
      }

      function IconTrash() {
        return svgIcon(
          [
            h('path', { key: 'a', d: 'M3 6h18' }),
            h('path', { key: 'b', d: 'M8 6V4h8v2' }),
            h('path', { key: 'c', d: 'M6 6l1 14h10l1-14' }),
          ],
          21,
        )
      }

      function IconEdit() {
        return svgIcon(
          [
            h('path', { key: 'a', d: 'M12 20h9' }),
            h('path', { key: 'b', d: 'M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z' }),
          ],
          21,
        )
      }

      function IconCheck() {
        return svgIcon([h('path', { key: 'a', d: 'M5 13l4 4L19 7' })], 18)
      }

      // ------------------------------------------------------------ 全局样式（完全对齐 DSH 宿主 Token）

      function ensureStyle() {
        if (typeof document === 'undefined') return
        var existing = document.getElementById(STYLE_ID)
        if (existing && existing.getAttribute('data-rev') === STYLE_REV) return
        if (existing && existing.parentNode) existing.parentNode.removeChild(existing)

        var css = [
          '.ph-root{',
          '  --ph-bg: var(--dsw-alias-bg-base, #0f141e);',
          '  --ph-surface: var(--dsw-alias-bg-layer-1, #161c28);',
          '  --ph-surface-2: var(--dsw-alias-bg-layer-2, #1d2433);',
          // 弹窗 / 抽屉背景用它：--dsw-alias-bg-overlay 在深色主题是 #61666B 的中灰，
          // 压在 #151517 的页面上像块白板（2026-12-11 用户反馈「白得吓人」）。
          // 换成 layer-2：深色 #2C2C2E、浅色 #FFF，正好比页面亮一档。
          '  --ph-overlay: var(--dsw-alias-bg-layer-2, #2c2c2e);',
          '  --ph-mask: var(--dsw-alias-bg-mask-1, rgba(0,0,0,.52));',
          '  --ph-border: var(--dsw-alias-border-l1, rgba(255,255,255,.10));',
          '  --ph-border-soft: var(--dsw-alias-border-l2, rgba(255,255,255,.06));',
          '  --ph-hover: var(--dsw-alias-interactive-bg-hover, rgba(255,255,255,.06));',
          '  --ph-text: var(--dsw-alias-label-primary, #eef2f8);',
          '  --ph-text-2: var(--dsw-alias-label-secondary, #9aa6ba);',
          '  --ph-text-3: var(--dsw-alias-label-tertiary, #6c778b);',
          '  --ph-brand: var(--dsw-alias-brand-primary, #4f7cff);',
          '  --ph-primary-bg: var(--dsw-alias-button-primary-fill, var(--dsw-alias-brand-primary, #4f7cff));',
          '  --ph-primary-hover: var(--dsw-alias-button-primary-hover, #648dff);',
          // 主色背景上的文字色：必须随主题翻转（暗色下主色是近白 #f9fafb，
          // 用恒为 #fff 的 label-on-color 会白底白字）。对齐 DSH 自带主按钮的写法。
          '  --ph-on-primary: var(--dsw-alias-label-primary-foreground, #ffffff);',
          '  --ph-ok: var(--dsw-alias-state-success-primary, #2fc58c);',
          '  --ph-warn: var(--dsw-alias-state-warn-primary, #f0a83a);',
          '  --ph-err: var(--dsw-alias-state-error-primary, #ef5c6f);',
          '  --ph-focus: var(--dsw-focus-ring-color, rgba(79,124,255,.45));',
          '  --ph-shadow: var(--dsw-elevation-prominent, 0 18px 48px rgba(0,0,0,.38));',
          '  display:flex;flex-direction:column;height:100%;min-height:0;width:100%;',
          '  color:var(--ph-text);font-size:19.5px;line-height:1.5;box-sizing:border-box;',
          '  background:var(--ph-bg);color-scheme:dark light;',
          '}',
          '.ph-root *,.ph-root *::before,.ph-root *::after{box-sizing:border-box;}',
          '.ph-root ::-webkit-scrollbar{width:9px;height:9px;}',
          '.ph-root ::-webkit-scrollbar-thumb{background:var(--dsw-alias-scrollbar-bg-l2, rgba(148,163,184,.26));border-radius:999px;}',
          '.ph-root ::-webkit-scrollbar-track{background:transparent;}',

          // 顶栏
          '.ph-head{display:flex;align-items:center;justify-content:space-between;gap:18px;padding:18px 30px;border-bottom:1px solid var(--ph-border-soft);background:var(--ph-surface);flex:none;min-height:81px;}',
          '.ph-head-left{display:flex;align-items:center;gap:15px;min-width:0;}',
          '.ph-brand-mark{width:42px;height:42px;border-radius:12px;display:inline-flex;align-items:center;justify-content:center;background:color-mix(in srgb,var(--ph-brand) 14%,transparent);color:var(--ph-brand);flex:none;}',
          '.ph-title{font-size:22.5px;font-weight:600;letter-spacing:-0.01em;white-space:nowrap;}',
          '.ph-head-right{display:flex;align-items:center;gap:12px;flex:none;}',

          // 胶囊状态徽章
          '.ph-pill{display:inline-flex;align-items:center;gap:9px;height:36px;padding:0 15px;border-radius:999px;font-size:17.25px;color:var(--ph-text-2);background:var(--ph-surface-2);border:1px solid var(--ph-border-soft);white-space:nowrap;transition:background .15s,border-color .15s;}',
          '.ph-pill.clickable{cursor:pointer;}',
          '.ph-pill.clickable:hover{background:var(--ph-hover);border-color:var(--ph-border);color:var(--ph-text);}',
          '.ph-pill .ph-dot{width:9px;height:9px;border-radius:50%;background:var(--ph-text-3);flex:none;}',
          '.ph-pill.ok .ph-dot{background:var(--ph-ok);}',
          '.ph-pill.warn{color:var(--ph-warn);border-color:color-mix(in srgb,var(--ph-warn) 36%,transparent);background:color-mix(in srgb,var(--ph-warn) 10%,transparent);}',
          '.ph-pill.warn .ph-dot{background:var(--ph-warn);}',
          '.ph-pill.err{color:var(--ph-err);border-color:color-mix(in srgb,var(--ph-err) 36%,transparent);background:color-mix(in srgb,var(--ph-err) 10%,transparent);}',
          '.ph-pill.err .ph-dot{background:var(--ph-err);}',

          // 分段导航
          '.ph-seg{display:inline-flex;align-items:center;gap:3px;padding:4.5px;border-radius:15px;background:var(--ph-bg);border:1px solid var(--ph-border-soft);}',
          '.ph-seg-btn{appearance:none;border:none;background:transparent;color:var(--ph-text-2);font-size:18.75px;font-weight:500;padding:7.5px 18px;border-radius:10.5px;cursor:pointer;transition:background .15s,color .15s;white-space:nowrap;line-height:1.25;}',
          '.ph-seg-btn:hover{color:var(--ph-text);background:var(--ph-hover);}',
          '.ph-seg-btn.active{background:var(--ph-surface-2);color:var(--ph-text);box-shadow:0 1.5px 3px rgba(0,0,0,.14);}',

          // 按钮体系
          '.ph-btn{appearance:none;display:inline-flex;align-items:center;justify-content:center;gap:9px;height:48px;padding:0 18px;border-radius:12px;border:1px solid var(--ph-border);background:var(--ph-surface-2);color:var(--ph-text);font-size:18.75px;font-weight:500;cursor:pointer;white-space:nowrap;transition:background .15s,border-color .15s,opacity .15s;}',
          '.ph-btn:hover:not(:disabled){background:var(--ph-hover);border-color:color-mix(in srgb,var(--ph-text) 18%,transparent);}',
          '.ph-btn:disabled{opacity:.48;cursor:not-allowed;}',
          '.ph-btn.sm{height:42px;padding:0 15px;font-size:18px;border-radius:10.5px;}',
          '.ph-btn.primary{background:var(--ph-primary-bg);border-color:transparent;color:var(--ph-on-primary);}',
          '.ph-btn.primary:hover:not(:disabled){background:var(--ph-primary-hover);}',
          '.ph-btn.ghost{background:transparent;border-color:transparent;color:var(--ph-text-2);}',
          '.ph-btn.ghost:hover:not(:disabled){background:var(--ph-hover);color:var(--ph-text);}',
          '.ph-btn.danger{color:var(--ph-err);border-color:color-mix(in srgb,var(--ph-err) 32%,transparent);background:color-mix(in srgb,var(--ph-err) 8%,transparent);}',
          '.ph-btn.danger:hover:not(:disabled){background:color-mix(in srgb,var(--ph-err) 16%,transparent);border-color:color-mix(in srgb,var(--ph-err) 50%,transparent);}',
          '.ph-iconbtn{appearance:none;width:48px;height:48px;padding:0;border-radius:12px;border:1px solid var(--ph-border-soft);background:transparent;color:var(--ph-text-2);display:inline-flex;align-items:center;justify-content:center;cursor:pointer;transition:background .15s,color .15s,border-color .15s;}',
          '.ph-iconbtn.sm{width:42px;height:42px;border-radius:10.5px;}',
          '.ph-iconbtn:hover:not(:disabled){background:var(--ph-hover);color:var(--ph-text);border-color:var(--ph-border);}',
          '.ph-iconbtn.active{background:color-mix(in srgb,var(--ph-brand) 16%,transparent);color:var(--ph-brand);border-color:color-mix(in srgb,var(--ph-brand) 36%,transparent);}',
          '.ph-iconbtn:disabled{opacity:.45;cursor:not-allowed;}',
          '@keyframes phSpin{from{transform:rotate(0deg);}to{transform:rotate(360deg);}}',
          '.ph-spin-wrap{display:inline-flex;align-items:center;justify-content:center;}',
          '.ph-spin-wrap.spinning{animation:phSpin .8s linear infinite;}',

          // 表单控件
          '.ph-input,.ph-select,.ph-textarea{width:100%;background:var(--ph-bg);color:var(--ph-text);border:1px solid var(--ph-border);border-radius:12px;padding:10.5px 15px;font-size:19.5px;font-family:inherit;outline:none;transition:border-color .15s,box-shadow .15s;}',
          '.ph-input:focus,.ph-select:focus,.ph-textarea:focus{border-color:var(--ph-brand);box-shadow:0 0 0 3px var(--ph-focus);}',
          '.ph-input::placeholder,.ph-textarea::placeholder{color:var(--ph-text-3);}',
          '.ph-textarea{resize:vertical;min-height:99px;line-height:1.5;}',
          '.ph-select{cursor:pointer;}',
          '.ph-root :focus-visible{outline:3px solid var(--ph-focus);outline-offset:1.5px;}',

          // 主内容容器
          '.ph-body{flex:1;min-height:0;overflow:auto;padding:24px 30px 30px;}',
          '.ph-body.fill{display:flex;flex-direction:column;overflow:hidden;padding:21px 30px 27px;}',

          // 提示条与空态
          '.ph-alert{display:flex;align-items:center;justify-content:space-between;gap:15px;padding:13.5px 18px;border-radius:13.5px;font-size:18.75px;margin-bottom:18px;border:1px solid var(--ph-border-soft);background:var(--ph-surface);}',
          '.ph-alert.err{color:var(--ph-err);border-color:color-mix(in srgb,var(--ph-err) 35%,transparent);background:color-mix(in srgb,var(--ph-err) 9%,transparent);}',
          '.ph-alert.warn{color:var(--ph-warn);border-color:color-mix(in srgb,var(--ph-warn) 35%,transparent);background:color-mix(in srgb,var(--ph-warn) 9%,transparent);}',
          '.ph-alert.ok{color:var(--ph-ok);border-color:color-mix(in srgb,var(--ph-ok) 35%,transparent);background:color-mix(in srgb,var(--ph-ok) 9%,transparent);}',
          '.ph-empty-card{max-width:660px;margin:84px auto;padding:42px 36px;text-align:center;border-radius:21px;background:var(--ph-surface);border:1px solid var(--ph-border-soft);}',
          '.ph-empty-title{font-size:22.5px;font-weight:600;margin-bottom:9px;}',
          '.ph-empty-desc{font-size:18.75px;color:var(--ph-text-2);margin-bottom:24px;}',
          '.ph-muted{color:var(--ph-text-3);font-size:18.75px;}',

          // 卡片
          '.ph-card{background:var(--ph-surface);border:1px solid var(--ph-border-soft);border-radius:18px;overflow:hidden;}',
          '.ph-card-head{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:16.5px 21px;border-bottom:1px solid var(--ph-border-soft);}',
          '.ph-card-title{font-size:19.5px;font-weight:600;color:var(--ph-text);display:flex;align-items:center;gap:12px;}',

          // ---------------- 日历 ----------------
          '.ph-cal-wrap{display:flex;flex-direction:column;flex:1;min-height:0;gap:18px;}',
          '.ph-cal-bar{display:flex;align-items:center;justify-content:space-between;gap:18px;flex-wrap:wrap;flex:none;}',
          '.ph-cal-nav{display:flex;align-items:center;gap:12px;}',
          '.ph-cal-month{font-size:24px;font-weight:600;letter-spacing:-0.01em;min-width:177px;text-align:center;}',
          '.ph-cal-chips{display:flex;align-items:center;gap:9px;flex-wrap:wrap;}',
          '.ph-chip{appearance:none;display:inline-flex;align-items:center;gap:7.5px;height:39px;padding:0 15px;border-radius:999px;border:1px solid var(--ph-border-soft);background:transparent;color:var(--ph-text-2);font-size:17.25px;cursor:pointer;transition:background .15s,color .15s,border-color .15s;}',
          '.ph-chip:hover{background:var(--ph-hover);color:var(--ph-text);}',
          '.ph-chip.active{background:color-mix(in srgb,var(--ph-brand) 14%,transparent);color:var(--ph-text);border-color:color-mix(in srgb,var(--ph-brand) 38%,transparent);}',
          '.ph-chip-dot{width:10.5px;height:10.5px;border-radius:50%;flex:none;}',
          '.ph-cal-main{display:grid;grid-template-columns:minmax(0,1fr) 450px;gap:21px;flex:1;min-height:0;}',
          '.ph-grid-card{display:flex;flex-direction:column;min-height:0;background:var(--ph-surface);border:1px solid var(--ph-border-soft);border-radius:18px;overflow:hidden;}',
          '.ph-weekdays{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));border-bottom:1px solid var(--ph-border-soft);background:color-mix(in srgb,var(--ph-surface-2) 55%,transparent);flex:none;}',
          '.ph-wd{text-align:center;font-size:17.25px;font-weight:500;color:var(--ph-text-3);padding:12px 0;}',
          '.ph-grid{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));grid-template-rows:repeat(6,minmax(0,1fr));flex:1;min-height:0;}',
          '.ph-cell{border-right:1px solid var(--ph-border-soft);border-bottom:1px solid var(--ph-border-soft);padding:9px 9px 7.5px;display:flex;flex-direction:column;gap:4.5px;min-height:0;overflow:hidden;cursor:pointer;transition:background .12s;position:relative;}',
          '.ph-cell:nth-child(7n){border-right:none;}',
          '.ph-cell:nth-last-child(-n+7){border-bottom:none;}',
          '.ph-cell:hover{background:var(--ph-hover);}',
          '.ph-cell.other{opacity:.42;}',
          '.ph-cell.selected{background:color-mix(in srgb,var(--ph-brand) 10%,transparent);box-shadow:inset 0 0 0 2.25px color-mix(in srgb,var(--ph-brand) 65%,transparent);z-index:1;}',
          '.ph-dayhead{display:flex;align-items:center;justify-content:space-between;flex:none;}',
          '.ph-daynum{display:inline-flex;align-items:center;justify-content:center;min-width:33px;height:33px;padding:0 7.5px;border-radius:999px;font-size:18px;font-weight:500;color:var(--ph-text-2);}',
          '.ph-cell.today .ph-daynum{background:var(--ph-primary-bg);color:var(--ph-on-primary);font-weight:600;}',
          '.ph-cell.selected:not(.today) .ph-daynum{color:var(--ph-text);font-weight:600;}',
          '.ph-cell-events{display:flex;flex-direction:column;gap:3px;min-height:0;overflow:hidden;}',
          '.ph-ev-pill{display:flex;align-items:center;gap:6px;padding:2.25px 7.5px;border-radius:7.5px;font-size:16.5px;line-height:1.35;color:var(--ph-text);background:color-mix(in srgb,var(--ev-color,var(--ph-brand)) 16%,transparent);border-left:3.75px solid var(--ev-color,var(--ph-brand));white-space:nowrap;overflow:hidden;text-overflow:ellipsis;cursor:pointer;}',
          '.ph-ev-pill:hover{background:color-mix(in srgb,var(--ev-color,var(--ph-brand)) 26%,transparent);}',
          '.ph-ev-time{color:var(--ph-text-2);font-size:15.75px;flex:none;}',
          '.ph-ev-more{font-size:15.75px;color:var(--ph-text-3);padding-left:6px;}',

          // 日历右侧栏 & 列表视图
          '.ph-cal-side{display:flex;flex-direction:column;gap:18px;min-height:0;}',
          '.ph-cal-side .ph-card{display:flex;flex-direction:column;min-height:0;}',
          '.ph-cal-side .ph-card:first-child{flex:1;}',
          '.ph-cal-side .ph-card:last-child{flex:1;}',
          '.ph-side-list{flex:1;min-height:0;overflow:auto;padding:12px;}',
          '.ph-side-empty{height:100%;min-height:138px;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:12px;color:var(--ph-text-3);font-size:18.75px;padding:24px;text-align:center;}',
          '.ph-ev-row{display:flex;align-items:flex-start;gap:13.5px;padding:12px 15px;border-radius:12px;cursor:pointer;transition:background .12s;}',
          '.ph-ev-row:hover{background:var(--ph-hover);}',
          '.ph-ev-bar{width:4.5px;align-self:stretch;min-height:42px;border-radius:3px;flex:none;background:var(--ev-color,var(--ph-brand));}',
          '.ph-ev-body{flex:1;min-width:0;}',
          '.ph-ev-title{font-size:19.5px;font-weight:500;color:var(--ph-text);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}',
          '.ph-ev-meta{font-size:17.25px;color:var(--ph-text-2);margin-top:3px;display:flex;gap:12px;flex-wrap:wrap;}',
          '.ph-agenda-scroll{flex:1;min-height:0;overflow:auto;display:flex;flex-direction:column;gap:15px;}',
          '.ph-agenda-day{background:var(--ph-surface);border:1px solid var(--ph-border-soft);border-radius:18px;padding:15px 21px;}',
          '.ph-agenda-head{font-size:18px;font-weight:600;color:var(--ph-text-2);margin-bottom:9px;display:flex;align-items:center;gap:12px;}',

          // ---------------- 待办 ----------------
          '.ph-todo-wrap{max-width:1170px;margin:0 auto;display:flex;flex-direction:column;gap:21px;}',
          '.ph-composer{display:flex;gap:12px;padding:12px;border-radius:18px;background:var(--ph-surface);border:1px solid var(--ph-border-soft);}',
          '.ph-composer .ph-input{border-color:transparent;background:transparent;padding:9px 12px;}',
          '.ph-composer .ph-input:focus{box-shadow:none;border-color:transparent;}',
          '.ph-todo-list{padding:9px;}',
          '.ph-todo-row{display:flex;align-items:center;gap:15px;padding:12px 15px;border-radius:12px;transition:background .12s;}',
          '.ph-todo-row:hover{background:var(--ph-hover);}',
          // 待办勾选框：原来 1.5px var(--ph-border)（深色主题只有 10% 白）+ 透明底，
          // 在深色面板上几乎看不见（2026-12-10 用户反馈「框颜色太浅」）。描边提到
          // 主文字色的 34%（浅色主题下自动变成深色描边），再给一层淡底把方框"垫"出来。
          '.ph-check{appearance:none;width:27px;height:27px;border-radius:9px;border:1.5px solid color-mix(in srgb,var(--ph-text) 34%,transparent);background:color-mix(in srgb,var(--ph-surface-2) 70%,transparent);color:var(--ph-on-primary);display:inline-flex;align-items:center;justify-content:center;cursor:pointer;flex:none;padding:0;transition:background .15s,border-color .15s;}',
          '.ph-check:hover{border-color:var(--ph-brand);}',
          '.ph-check.on{background:var(--ph-primary-bg);border-color:var(--ph-primary-bg);}',
          '.ph-todo-text{flex:1;min-width:0;word-break:break-word;cursor:text;}',
          '.ph-todo-row.done .ph-todo-text{color:var(--ph-text-3);text-decoration:line-through;}',
          '.ph-row-ops{display:flex;align-items:center;gap:6px;opacity:0;transition:opacity .12s;flex:none;}',
          '.ph-todo-row:hover .ph-row-ops,.ph-todo-row.confirming .ph-row-ops{opacity:1;}',

          // ---------------- 收藏 ----------------
          '.ph-fav-wrap{display:grid;grid-template-columns:420px minmax(0,1fr);gap:21px;flex:1;min-height:0;}',
          '.ph-fav-list-card,.ph-fav-detail-card{display:flex;flex-direction:column;min-height:0;background:var(--ph-surface);border:1px solid var(--ph-border-soft);border-radius:18px;overflow:hidden;}',
          '.ph-fav-toolbar{display:flex;align-items:center;gap:9px;padding:15px;border-bottom:1px solid var(--ph-border-soft);flex:none;}',
          '.ph-search-box{position:relative;flex:1;min-width:0;display:flex;align-items:center;}',
          '.ph-search-box .ph-search-ico{position:absolute;left:13.5px;color:var(--ph-text-3);pointer-events:none;display:inline-flex;}',
          '.ph-search-box .ph-input{padding-left:45px;height:45px;font-size:18.75px;}',
          '.ph-fav-items{flex:1;min-height:0;overflow:auto;padding:9px;}',
          '.ph-fav-item{display:flex;flex-direction:column;gap:3px;padding:13.5px 15px;border-radius:12px;cursor:pointer;transition:background .12s;}',
          '.ph-fav-item:hover{background:var(--ph-hover);}',
          '.ph-fav-item.active{background:color-mix(in srgb,var(--ph-brand) 14%,transparent);}',
          '.ph-fav-item-title{font-size:19.5px;font-weight:500;color:var(--ph-text);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}',
          '.ph-fav-item-meta{font-size:16.5px;color:var(--ph-text-3);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}',
          '.ph-fav-editor-area{flex:1;min-height:0;display:flex;flex-direction:column;}',
          '.ph-md-view{flex:1;min-height:0;overflow:auto;padding:27px 33px;line-height:1.7;color:var(--ph-text);}',
          '.ph-md-view h1{font-size:28.5px;margin:0 0 18px;font-weight:600;}',
          '.ph-md-view h2{font-size:24px;margin:27px 0 12px;font-weight:600;}',
          '.ph-md-view h3{font-size:21px;margin:21px 0 9px;font-weight:600;}',
          '.ph-md-view p{margin:0 0 15px;}',
          '.ph-md-view ul,.ph-md-view ol{margin:0 0 15px;padding-left:30px;}',
          '.ph-md-view blockquote{margin:0 0 15px;padding:9px 18px;border-left:4.5px solid var(--ph-brand);background:var(--ph-surface-2);border-radius:0 9px 9px 0;color:var(--ph-text-2);}',
          '.ph-md-view code{font-family:Consolas,ui-monospace,monospace;font-size:18px;padding:1.5px 7.5px;border-radius:7.5px;background:var(--ph-surface-2);}',
          '.ph-md-view pre{margin:0 0 18px;padding:18px 21px;border-radius:12px;background:var(--ph-bg);border:1px solid var(--ph-border-soft);overflow:auto;}',
          '.ph-md-view pre code{background:transparent;padding:0;}',
          '.ph-md-view a{color:var(--dsw-alias-link, var(--ph-brand));text-decoration:none;}',
          '.ph-md-view a:hover{text-decoration:underline;}',
          '.ph-md-view img{max-width:100%;border-radius:12px;margin:9px 0;border:1px solid var(--ph-border-soft);}',
          '.ph-md-edit{flex:1;min-height:0;width:100%;border:none;border-radius:0;background:var(--ph-bg);color:var(--ph-text);padding:24px 30px;font-family:Consolas,ui-monospace,monospace;font-size:19.5px;line-height:1.65;resize:none;outline:none;}',

          // ---------------- 联系人 ----------------
          '.ph-contact-wrap{max-width:1290px;margin:0 auto;display:flex;flex-direction:column;gap:18px;}',
          '.ph-contact-bar{display:flex;align-items:center;gap:15px;}',
          '.ph-contact-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(390px,1fr));gap:15px;}',
          '.ph-contact-card{display:flex;align-items:flex-start;gap:16.5px;padding:18px 21px;border-radius:16.5px;background:var(--ph-surface);border:1px solid var(--ph-border-soft);cursor:pointer;transition:background .15s,border-color .15s;}',
          '.ph-contact-card:hover{background:var(--ph-surface-2);border-color:var(--ph-border);}',
          '.ph-avatar{width:54px;height:54px;border-radius:15px;background:color-mix(in srgb,var(--ph-brand) 16%,transparent);color:var(--ph-brand);font-size:21px;font-weight:600;display:inline-flex;align-items:center;justify-content:center;flex:none;}',
          '.ph-contact-info{flex:1;min-width:0;}',
          '.ph-contact-name{font-size:20.25px;font-weight:600;color:var(--ph-text);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}',
          '.ph-contact-sub{font-size:18px;color:var(--ph-text-2);margin-top:4.5px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}',

          // ---------------- 冲突 ----------------
          '.ph-conflict-wrap{max-width:1560px;margin:0 auto;display:flex;flex-direction:column;gap:21px;}',
          '.ph-conflict-cols{display:grid;grid-template-columns:1fr 1fr;gap:15px;padding:18px 21px;}',
          '.ph-conflict-pane{background:var(--ph-bg);border:1px solid var(--ph-border-soft);border-radius:13.5px;overflow:hidden;display:flex;flex-direction:column;}',
          '.ph-conflict-pane-head{padding:10.5px 15px;font-size:18px;font-weight:600;color:var(--ph-text-2);border-bottom:1px solid var(--ph-border-soft);background:var(--ph-surface-2);}',
          '.ph-conflict-text{max-height:480px;overflow:auto;font-family:Consolas,ui-monospace,monospace;font-size:18px;line-height:1.55;}',
          '.ph-conflict-line{display:flex;gap:12px;padding:0 15px;}',
          '.ph-conflict-line.changed{background:color-mix(in srgb,var(--ph-warn) 14%,transparent);}',
          '.ph-conflict-lineno{width:42px;text-align:right;color:var(--ph-text-3);user-select:none;flex:none;}',
          '.ph-conflict-linebody{white-space:pre-wrap;word-break:break-word;flex:1;}',
          '.ph-conflict-note{padding:27px;color:var(--ph-text-3);font-size:18.75px;text-align:center;}',
          '.ph-conflict-foot{display:flex;align-items:center;justify-content:flex-end;gap:12px;padding:15px 21px;border-top:1px solid var(--ph-border-soft);flex-wrap:wrap;}',

          // ---------------- 设置页（极简居中双卡） ----------------
          '.ph-set-wrap{max-width:1020px;margin:0 auto;display:flex;flex-direction:column;gap:24px;padding-bottom:36px;}',
          '.ph-set-top{display:flex;align-items:center;justify-content:space-between;gap:15px;}',
          '.ph-set-title{font-size:25.5px;font-weight:600;}',
          '.ph-set-card{background:var(--ph-surface);border:1px solid var(--ph-border-soft);border-radius:18px;overflow:hidden;}',
          '.ph-set-card-head{display:flex;align-items:center;justify-content:space-between;gap:15px;padding:21px 27px;border-bottom:1px solid var(--ph-border-soft);}',
          '.ph-set-card-title{font-size:21px;font-weight:600;}',
          '.ph-set-card-sub{font-size:18px;color:var(--ph-text-3);margin-top:3px;}',
          '.ph-set-body{padding:24px 27px;display:flex;flex-direction:column;gap:18px;}',
          '.ph-form-grid{display:grid;grid-template-columns:162px minmax(0,1fr);align-items:center;gap:15px 21px;}',
          '.ph-form-label{font-size:18.75px;color:var(--ph-text-2);}',
          '.ph-form-row{display:flex;align-items:center;gap:12px;}',
          '.ph-set-foot{display:flex;align-items:center;justify-content:space-between;gap:15px;padding:18px 27px;border-top:1px solid var(--ph-border-soft);background:color-mix(in srgb,var(--ph-surface-2) 40%,transparent);flex-wrap:wrap;}',
          '.ph-set-actions{display:flex;align-items:center;gap:12px;flex-wrap:wrap;}',
          '.ph-disclosure-btn{appearance:none;background:transparent;border:none;color:var(--ph-text-2);font-size:18.75px;display:inline-flex;align-items:center;gap:9px;padding:6px 0;cursor:pointer;}',
          '.ph-disclosure-btn:hover{color:var(--ph-text);}',
          '.ph-advanced-box{padding:18px 21px;border-radius:13.5px;background:var(--ph-bg);border:1px solid var(--ph-border-soft);display:flex;flex-direction:column;gap:15px;}',
          '.ph-check-label{display:inline-flex;align-items:center;gap:12px;font-size:18.75px;color:var(--ph-text-2);cursor:pointer;user-select:none;}',
          '.ph-check-label input{accent-color:var(--ph-brand);width:21px;height:21px;cursor:pointer;}',

          // ---------------- 弹窗 ----------------
          '.ph-mask{position:fixed;inset:0;z-index:999;background:var(--ph-mask);backdrop-filter:blur(6px);display:flex;align-items:center;justify-content:center;padding:30px;}',
          '.ph-modal{width:100%;max-width:690px;max-height:88vh;display:flex;flex-direction:column;background:var(--ph-overlay);border:1px solid var(--ph-border);border-radius:21px;box-shadow:var(--ph-shadow);overflow:hidden;}',
          '.ph-modal-head{display:flex;align-items:center;justify-content:space-between;padding:21px 27px;border-bottom:1px solid var(--ph-border-soft);flex:none;}',
          '.ph-modal-title{font-size:22.5px;font-weight:600;}',
          '.ph-modal-body{padding:24px 27px;overflow:auto;display:flex;flex-direction:column;gap:18px;}',
          '.ph-modal-foot{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:18px 27px;border-top:1px solid var(--ph-border-soft);flex:none;}',
          '.ph-field{display:flex;flex-direction:column;gap:7.5px;}',
          '.ph-field-row{display:grid;grid-template-columns:1fr 1fr;gap:15px;}',
          '.ph-label{font-size:18px;font-weight:500;color:var(--ph-text-2);}',

          '@media (max-width: 1350px){',
          '  .ph-cal-main{grid-template-columns:1fr;}',
          '  .ph-cal-side{flex-direction:row;max-height:330px;}',
          '  .ph-fav-wrap{grid-template-columns:330px minmax(0,1fr);}',
          '  .ph-conflict-cols{grid-template-columns:1fr;}',
          '}',
          '@media (max-width: 1020px){',
          '  .ph-head{flex-wrap:wrap;padding:15px 21px;}',
          '  .ph-form-grid{grid-template-columns:1fr;gap:9px;}',
          '  .ph-fav-wrap{grid-template-columns:1fr;}',
          '}',
        ].join('\n')

        var style = document.createElement('style')
        style.id = STYLE_ID
        style.setAttribute('data-rev', STYLE_REV)
        style.textContent = css
        document.head.appendChild(style)
      }

      // ------------------------------------------------------------ 通用小组件

      function useTimedConfirm(timeoutMs) {
        var s = React.useState(false)
        var armed = s[0]
        var setArmed = s[1]
        var timer = React.useRef(null)

        React.useEffect(function () {
          return function () {
            if (timer.current) clearTimeout(timer.current)
          }
        }, [])

        function arm() {
          if (timer.current) clearTimeout(timer.current)
          setArmed(true)
          timer.current = setTimeout(function () {
            setArmed(false)
            timer.current = null
          }, timeoutMs || 3500)
        }

        function reset() {
          if (timer.current) clearTimeout(timer.current)
          timer.current = null
          setArmed(false)
        }

        return [armed, arm, reset]
      }

      function ModalShell(props) {
        React.useEffect(function () {
          function onKey(e) {
            if (e.key === 'Escape' && props.onClose) props.onClose()
          }
          window.addEventListener('keydown', onKey)
          return function () {
            window.removeEventListener('keydown', onKey)
          }
        }, [props.onClose])

        return h(
          'div',
          {
            className: 'ph-mask',
            onMouseDown: function (e) {
              if (e.target === e.currentTarget && props.onClose) props.onClose()
            },
          },
          h(
            'div',
            { className: 'ph-modal', role: 'dialog', 'aria-modal': 'true' },
            h(
              'div',
              { className: 'ph-modal-head' },
              h('div', { className: 'ph-modal-title' }, props.title),
              h(
                'button',
                { type: 'button', className: 'ph-iconbtn sm', onClick: props.onClose, title: t('close') },
                h(IconClose, null),
              ),
            ),
            h('div', { className: 'ph-modal-body' }, props.children),
            props.footer ? h('div', { className: 'ph-modal-foot' }, props.footer) : null,
          ),
        )
      }

      function BirthdayInput(props) {
        var value = String(props.value || '').trim()
        var isShort = /^--\d{2}-\d{2}$/.test(value)
        var sNoYear = React.useState(isShort)
        var noYear = sNoYear[0]
        var setNoYear = sNoYear[1]

        React.useEffect(function () {
          if (/^--\d{2}-\d{2}$/.test(value)) setNoYear(true)
        }, [value])

        var month = 1
        var day = 1
        if (/^--(\d{2})-(\d{2})$/.test(value)) {
          month = Number(value.slice(2, 4)) || 1
          day = Number(value.slice(5, 7)) || 1
        } else if (/^(\d{4})-(\d{2})-(\d{2})$/.test(value)) {
          month = Number(value.slice(5, 7)) || 1
          day = Number(value.slice(8, 10)) || 1
        }
        var maxDay = daysInMonth(month, null)
        if (day > maxDay) day = maxDay

        function toggleMode(checked) {
          setNoYear(checked)
          if (checked) {
            props.onChange('--' + pad2(month) + '-' + pad2(Math.min(day, daysInMonth(month, null))))
          } else if (/^--(\d{2})-(\d{2})$/.test(value)) {
            props.onChange('')
          }
        }

        function setMonthDay(nextM, nextD) {
          var m = Number(nextM) || 1
          var limit = daysInMonth(m, null)
          var d = Math.min(Number(nextD) || 1, limit)
          props.onChange('--' + pad2(m) + '-' + pad2(d))
        }

        var months = []
        for (var i = 1; i <= 12; i++) months.push(i)
        var days = []
        for (var j = 1; j <= maxDay; j++) days.push(j)

        return h(
          'div',
          { style: { display: 'flex', flexDirection: 'column', gap: '12px' } },
          noYear
            ? h(
                'div',
                { className: 'ph-field-row' },
                h(
                  'select',
                  {
                    className: 'ph-select',
                    disabled: props.disabled,
                    value: String(month),
                    onChange: function (e) {
                      setMonthDay(e.target.value, day)
                    },
                  },
                  months.map(function (m) {
                    return h('option', { key: m, value: String(m) }, t('contactMonth', { m: m }))
                  }),
                ),
                h(
                  'select',
                  {
                    className: 'ph-select',
                    disabled: props.disabled,
                    value: String(day),
                    onChange: function (e) {
                      setMonthDay(month, e.target.value)
                    },
                  },
                  days.map(function (d) {
                    return h('option', { key: d, value: String(d) }, t('contactDay', { d: d }))
                  }),
                ),
              )
            : h('input', {
                type: 'date',
                className: 'ph-input',
                disabled: props.disabled,
                value: /^\d{4}-\d{2}-\d{2}$/.test(value) ? value : '',
                onChange: function (e) {
                  props.onChange(e.target.value)
                },
              }),
          h(
            'label',
            { className: 'ph-check-label' },
            h('input', {
              type: 'checkbox',
              disabled: props.disabled,
              checked: noYear,
              onChange: function (e) {
                toggleMode(e.target.checked)
              },
            }),
            h('span', null, t('contactNoYear')),
          ),
        )
      }

      // ------------------------------------------------------------ 统一联系人弹窗（新建 / 编辑 / 生日反查三合一）

      // 后端 CardDAV 返回的 phones/emails 是 [{ value, type }]，旧数据可能是纯字符串。
      // 界面输入框和表格统一取纯文本，避免把对象直接当 React 子节点渲染或序列化成 [object Object]。
      function contactValue(item) {
        if (typeof item === 'string') return item
        return item && typeof item === 'object' && typeof item.value === 'string' ? item.value : ''
      }

      function contactValues(list) {
        return (Array.isArray(list) ? list : []).map(contactValue).filter(function (value) {
          return value !== ''
        })
      }

      function ContactModal(props) {
        var mode = props.mode || 'create' // 'create' | 'edit' | 'birthday'
        var contact = props.contact || null
        var readOnly = Boolean(contact && contact.readOnly)

        var sBooks = React.useState([])
        var books = sBooks[0]
        var setBooks = sBooks[1]
        var sBook = React.useState('')
        var bookHref = sBook[0]
        var setBookHref = sBook[1]
        var sFn = React.useState(contact ? contact.fn || '' : '')
        var fn = sFn[0]
        var setFn = sFn[1]
        var sDate = React.useState(contact ? (mode === 'birthday' ? contact.date || contact.bday || '' : contact.bday || '') : '')
        var dateVal = sDate[0]
        var setDateVal = sDate[1]
        var sPhones = React.useState(contact ? contactValues(contact.phones).join(', ') : '')
        var phonesText = sPhones[0]
        var setPhonesText = sPhones[1]
        var sEmails = React.useState(contact ? contactValues(contact.emails).join(', ') : '')
        var emailsText = sEmails[0]
        var setEmailsText = sEmails[1]
        var sNote = React.useState(contact ? contact.note || '' : '')
        var note = sNote[0]
        var setNote = sNote[1]
        var sBusy = React.useState(false)
        var busy = sBusy[0]
        var setBusy = sBusy[1]
        var sErr = React.useState(null)
        var err = sErr[0]
        var setErr = sErr[1]
        var delConfirm = useTimedConfirm(3500)

        React.useEffect(function () {
          if (mode !== 'create') return
          var active = true
          api('calendar', 'contact-books')
            .then(function (res) {
              if (!active) return
              var list = (res && (res.addressbooks || res.books)) || []
              var writable = list.filter(function (b) {
                return !b.readOnly
              })
              setBooks(writable)
              if (writable.length > 0) setBookHref(writable[0].href)
              else setErr(t('contactBookEmpty'))
            })
            .catch(function (e) {
              if (active) setErr(errorText(e))
            })
          return function () {
            active = false
          }
        }, [mode])

        function save() {
          if (busy || readOnly) return
          var cleanFn = String(fn || '').trim()
          if (!cleanFn) {
            setErr(t('contactNameRequired'))
            return
          }
          var cleanDate = String(dateVal || '').trim()
          if (mode === 'birthday' && !cleanDate) {
            setErr(t('contactBdayRequired'))
            return
          }
          var bErr = birthdayError(cleanDate)
          if (bErr) {
            setErr(bErr)
            return
          }
          setBusy(true)
          setErr(null)

          var req
          if (mode === 'create') {
            req = api('calendar', 'contact-create', {
              book: bookHref || '',
              fn: cleanFn,
              bday: cleanDate,
              phones: splitListText(phonesText),
              emails: splitListText(emailsText),
              note: String(note || ''),
            })
          } else if (mode === 'birthday') {
            req = api('calendar', 'save-birthday-contact', {
              href: contact.href,
              etag: contact.etag || null,
              field: contact.field || 'BDAY',
              date: cleanDate,
              fn: cleanFn,
              phones: splitListText(phonesText),
              emails: splitListText(emailsText),
              note: String(note || ''),
            })
          } else {
            req = api('calendar', 'contact-save', {
              href: contact.href,
              etag: contact.etag || null,
              fn: cleanFn,
              bday: cleanDate,
              phones: splitListText(phonesText),
              emails: splitListText(emailsText),
              note: String(note || ''),
            })
          }

          req
            .then(function () {
              props.onSaved()
            })
            .catch(function (e) {
              setErr(errorText(e))
            })
            .then(function () {
              setBusy(false)
            })
        }

        function remove() {
          if (busy || readOnly || !contact) return
          if (!delConfirm[0]) {
            delConfirm[1]()
            return
          }
          setBusy(true)
          setErr(null)
          api('calendar', 'contact-delete', { href: contact.href, etag: contact.etag || null })
            .then(function () {
              props.onSaved()
            })
            .catch(function (e) {
              setErr(errorText(e))
              delConfirm[2]()
            })
            .then(function () {
              setBusy(false)
            })
        }

        var title = mode === 'create' ? t('contactNew') : mode === 'birthday' ? t('contactBirthdayEdit') : t('contactEdit')

        var footer = h(
          React.Fragment,
          null,
          mode !== 'create' && !readOnly
            ? h(
                'button',
                { type: 'button', className: 'ph-btn danger', disabled: busy, onClick: remove },
                delConfirm[0] ? t('confirmDel') : t('del'),
              )
            : h('span', null),
          h(
            'div',
            { style: { display: 'flex', gap: '12px' } },
            h('button', { type: 'button', className: 'ph-btn', disabled: busy, onClick: props.onClose }, t('cancel')),
            !readOnly
              ? h('button', { type: 'button', className: 'ph-btn primary', disabled: busy, onClick: save }, busy ? t('saving') : t('save'))
              : null,
          ),
        )

        return h(
          ModalShell,
          { title: title, onClose: props.onClose, footer: footer },
          readOnly ? h('div', { className: 'ph-alert warn' }, t('contactReadOnly')) : null,
          err ? h('div', { className: 'ph-alert err' }, err) : null,
          mode === 'create' && books.length > 1
            ? h(
                'div',
                { className: 'ph-field' },
                h('label', { className: 'ph-label' }, t('contactBook')),
                h(
                  'select',
                  {
                    className: 'ph-select',
                    value: bookHref,
                    onChange: function (e) {
                      setBookHref(e.target.value)
                    },
                  },
                  books.map(function (b) {
                    return h('option', { key: b.href, value: b.href }, b.name || b.href)
                  }),
                ),
              )
            : null,
          h(
            'div',
            { className: 'ph-field' },
            h('label', { className: 'ph-label' }, t('contactName')),
            h('input', {
              className: 'ph-input',
              disabled: readOnly,
              placeholder: t('contactNamePlaceholder'),
              value: fn,
              onChange: function (e) {
                setFn(e.target.value)
              },
            }),
          ),
          h(
            'div',
            { className: 'ph-field' },
            h('label', { className: 'ph-label' }, mode === 'birthday' ? t('contactDate') : t('contactBirthday')),
            h(BirthdayInput, { value: dateVal, disabled: readOnly, onChange: setDateVal }),
          ),
          h(
            'div',
            { className: 'ph-field-row' },
            h(
              'div',
              { className: 'ph-field' },
              h('label', { className: 'ph-label' }, t('contactPhones')),
              h('input', {
                className: 'ph-input',
                disabled: readOnly,
                placeholder: t('contactPhonesPlaceholder'),
                value: phonesText,
                onChange: function (e) {
                  setPhonesText(e.target.value)
                },
              }),
            ),
            h(
              'div',
              { className: 'ph-field' },
              h('label', { className: 'ph-label' }, t('contactEmails')),
              h('input', {
                className: 'ph-input',
                disabled: readOnly,
                placeholder: t('contactEmailsPlaceholder'),
                value: emailsText,
                onChange: function (e) {
                  setEmailsText(e.target.value)
                },
              }),
            ),
          ),
          h(
            'div',
            { className: 'ph-field' },
            h('label', { className: 'ph-label' }, t('contactNote')),
            h('textarea', {
              className: 'ph-textarea',
              disabled: readOnly,
              placeholder: t('contactNotePlaceholder'),
              value: note,
              onChange: function (e) {
                setNote(e.target.value)
              },
            }),
          ),
        )
      }

      // ------------------------------------------------------------ 日程编辑弹窗

      function EventModal(props) {
        var ev = props.event || null
        var isEdit = Boolean(ev && ev.href)
        var calendars = props.calendars || []
        var writableCalendars = calendars.filter(function (c) {
          return !c.readOnly
        })
        var matchedCal = isEdit
          ? calendars.find(function (c) {
              return c.name === calendarNameOf(ev)
            })
          : null
        var readOnly = Boolean(isEdit && ((matchedCal && matchedCal.readOnly) || ev.readOnly))

        var seedDate = props.seedDay || new Date()
        var initAllDay = isEdit ? Boolean(ev.allDay) : false

        function initStart() {
          if (isEdit && ev.start != null) {
            var sd = new Date(ev.start)
            return initAllDay ? toDateInput(sd) : toDateTimeInput(sd)
          }
          var d = new Date(seedDate.getFullYear(), seedDate.getMonth(), seedDate.getDate(), 9, 0)
          return toDateTimeInput(d)
        }

        function initEnd() {
          if (isEdit && ev.end != null) {
            var ed = ev.allDay ? new Date(Math.max(ev.start, ev.end - 1)) : new Date(ev.end)
            return initAllDay ? toDateInput(ed) : toDateTimeInput(ed)
          }
          var d = new Date(seedDate.getFullYear(), seedDate.getMonth(), seedDate.getDate(), 10, 0)
          return toDateTimeInput(d)
        }

        var sSummary = React.useState(isEdit ? ev.summary || '' : '')
        var summary = sSummary[0]
        var setSummary = sSummary[1]
        var sCal = React.useState(
          isEdit
            ? calendarNameOf(ev)
            : props.defaultCalendar || (writableCalendars[0] ? writableCalendars[0].name : ''),
        )
        var calendarName = sCal[0]
        var setCalendarName = sCal[1]
        var sAllDay = React.useState(initAllDay)
        var allDay = sAllDay[0]
        var setAllDay = sAllDay[1]
        var sStart = React.useState(initStart)
        var startText = sStart[0]
        var setStartText = sStart[1]
        var sEnd = React.useState(initEnd)
        var endText = sEnd[0]
        var setEndText = sEnd[1]
        var sLoc = React.useState(isEdit ? ev.location || '' : '')
        var location = sLoc[0]
        var setLocation = sLoc[1]
        var sDesc = React.useState(isEdit ? ev.description || '' : '')
        var description = sDesc[0]
        var setDescription = sDesc[1]
        var sBusy = React.useState(false)
        var busy = sBusy[0]
        var setBusy = sBusy[1]
        var sErr = React.useState(null)
        var err = sErr[0]
        var setErr = sErr[1]
        var sBdayContact = React.useState(null)
        var bdayContact = sBdayContact[0]
        var setBdayContact = sBdayContact[1]
        var sBdayBusy = React.useState(false)
        var bdayBusy = sBdayBusy[0]
        var setBdayBusy = sBdayBusy[1]
        var delConfirm = useTimedConfirm(3500)

        // 切换全天时自动规整时间格式，避免 datetime-local 清空
        function toggleAllDay(next) {
          setAllDay(next)
          if (next) {
            if (startText) setStartText(startText.slice(0, 10))
            if (endText) setEndText(endText.slice(0, 10))
          } else {
            if (startText && startText.length === 10) setStartText(startText + 'T09:00')
            if (endText && endText.length === 10) setEndText(endText + 'T10:00')
          }
        }

        function save() {
          if (busy || readOnly) return
          var cleanSummary = String(summary || '').trim()
          if (!cleanSummary) {
            setErr(t('eventTitleRequired'))
            return
          }
          if (!startText) {
            setErr(t('eventStartRequired'))
            return
          }
          var startVal = allDay ? startText.slice(0, 10) : startText
          var endVal = endText ? (allDay ? endText.slice(0, 10) : endText) : ''
          var pat = allDay ? /^\d{4}-\d{2}-\d{2}$/ : /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/
          if (!pat.test(startVal) || (endVal && !pat.test(endVal))) {
            setErr(t('eventDateInvalid'))
            return
          }
          if (endVal && endVal < startVal) {
            setErr(t('eventEndBeforeStart'))
            return
          }
          setBusy(true)
          setErr(null)
          var payload = {
            summary: cleanSummary,
            description: description,
            location: location,
            startAt: startVal,
            endAt: endVal,
            allDay: allDay,
          }
          var req = isEdit
            ? api('calendar', 'update', Object.assign({ href: ev.href, etag: ev.etag || null }, payload))
            : api('calendar', 'create', Object.assign({ calendar: calendarName || undefined }, payload))
          req
            .then(function () {
              props.onSaved()
            })
            .catch(function (e) {
              setErr(errorText(e))
            })
            .then(function () {
              setBusy(false)
            })
        }

        function remove() {
          if (busy || readOnly) return
          if (!delConfirm[0]) {
            delConfirm[1]()
            return
          }
          setBusy(true)
          setErr(null)
          api('calendar', 'delete', { href: ev.href, etag: ev.etag || null })
            .then(function () {
              props.onSaved()
            })
            .catch(function (e) {
              setErr(errorText(e))
              delConfirm[2]()
            })
            .then(function () {
              setBusy(false)
            })
        }

        function openBirthdayContact() {
          if (bdayBusy) return
          setBdayBusy(true)
          setErr(null)
          api('calendar', 'birthday-contact', { href: ev.href, uid: ev.uid })
            .then(function (res) {
              if (res && res.contact) setBdayContact(res.contact)
              else setErr('未在通讯录找到对应联系人')
            })
            .catch(function (e) {
              setErr(errorText(e))
            })
            .then(function () {
              setBdayBusy(false)
            })
        }

        if (bdayContact) {
          return h(ContactModal, {
            mode: 'birthday',
            contact: bdayContact,
            onClose: function () {
              setBdayContact(null)
            },
            onSaved: function () {
              setBdayContact(null)
              props.onSaved()
            },
          })
        }

        var title = !isEdit ? t('eventNewTitle') : readOnly ? t('eventViewTitle') : t('eventEditTitle')

        var footer = h(
          React.Fragment,
          null,
          h(
            'div',
            { style: { display: 'flex', gap: '12px' } },
            isEdit && !readOnly
              ? h(
                  'button',
                  { type: 'button', className: 'ph-btn danger', disabled: busy, onClick: remove },
                  delConfirm[0] ? t('confirmDel') : t('del'),
                )
              : null,
            isEdit && isBirthdayEvent(ev)
              ? h(
                  'button',
                  { type: 'button', className: 'ph-btn', disabled: bdayBusy, onClick: openBirthdayContact },
                  bdayBusy ? t('eventBirthdayLoading') : t('eventEditBirthday'),
                )
              : null,
          ),
          h(
            'div',
            { style: { display: 'flex', gap: '12px' } },
            h('button', { type: 'button', className: 'ph-btn', disabled: busy, onClick: props.onClose }, t('cancel')),
            !readOnly
              ? h('button', { type: 'button', className: 'ph-btn primary', disabled: busy, onClick: save }, busy ? t('saving') : t('save'))
              : null,
          ),
        )

        return h(
          ModalShell,
          { title: title, onClose: props.onClose, footer: footer },
          readOnly ? h('div', { className: 'ph-alert warn' }, t('eventReadOnly')) : null,
          err ? h('div', { className: 'ph-alert err' }, err) : null,
          h(
            'div',
            { className: 'ph-field' },
            h('label', { className: 'ph-label' }, t('eventTitle')),
            h('input', {
              className: 'ph-input',
              disabled: readOnly,
              placeholder: t('eventTitlePlaceholder'),
              value: summary,
              onChange: function (e) {
                setSummary(e.target.value)
              },
            }),
          ),
          !isEdit && writableCalendars.length > 0
            ? h(
                'div',
                { className: 'ph-field' },
                h('label', { className: 'ph-label' }, t('eventCalendar')),
                h(
                  'select',
                  {
                    className: 'ph-select',
                    value: calendarName,
                    onChange: function (e) {
                      setCalendarName(e.target.value)
                    },
                  },
                  writableCalendars.map(function (c) {
                    return h('option', { key: c.name, value: c.name }, c.name)
                  }),
                ),
              )
            : null,
          h(
            'label',
            { className: 'ph-check-label' },
            h('input', {
              type: 'checkbox',
              disabled: readOnly,
              checked: allDay,
              onChange: function (e) {
                toggleAllDay(e.target.checked)
              },
            }),
            h('span', null, t('eventAllDay')),
          ),
          h(
            'div',
            { className: 'ph-field-row' },
            h(
              'div',
              { className: 'ph-field' },
              h('label', { className: 'ph-label' }, t('eventStart')),
              h('input', {
                type: allDay ? 'date' : 'datetime-local',
                className: 'ph-input',
                disabled: readOnly,
                value: startText,
                onChange: function (e) {
                  setStartText(e.target.value)
                },
              }),
            ),
            h(
              'div',
              { className: 'ph-field' },
              h('label', { className: 'ph-label' }, t('eventEnd')),
              h('input', {
                type: allDay ? 'date' : 'datetime-local',
                className: 'ph-input',
                disabled: readOnly,
                value: endText,
                onChange: function (e) {
                  setEndText(e.target.value)
                },
              }),
            ),
          ),
          h(
            'div',
            { className: 'ph-field' },
            h('label', { className: 'ph-label' }, t('eventLocation')),
            h('input', {
              className: 'ph-input',
              disabled: readOnly,
              placeholder: t('eventLocationPlaceholder'),
              value: location,
              onChange: function (e) {
                setLocation(e.target.value)
              },
            }),
          ),
          h(
            'div',
            { className: 'ph-field' },
            h('label', { className: 'ph-label' }, t('eventDesc')),
            h('textarea', {
              className: 'ph-textarea',
              disabled: readOnly,
              placeholder: t('eventDescPlaceholder'),
              value: description,
              onChange: function (e) {
                setDescription(e.target.value)
              },
            }),
          ),
        )
      }

      // ------------------------------------------------------------ 日历视图

      function CalendarView(props) {
        var seed = viewCache.calendar
        var initRange = monthGridRange(new Date())
        var seedEvents = seed && seed.rangeKey === rangeKeyOf(initRange) ? seed.events || [] : []

        var sStatus = React.useState(seed ? seed.status : null)
        var status = sStatus[0]
        var setStatus = sStatus[1]
        var sCals = React.useState((seed && seed.calendars) || [])
        var calendars = sCals[0]
        var setCalendars = sCals[1]
        var sEvents = React.useState(seedEvents)
        var events = sEvents[0]
        var setEvents = sEvents[1]
        var sCursor = React.useState(new Date())
        var cursor = sCursor[0]
        var setCursor = sCursor[1]
        var sSelected = React.useState(new Date())
        var selectedDay = sSelected[0]
        var setSelectedDay = sSelected[1]
        var sView = React.useState('month')
        var view = sView[0]
        var setView = sView[1]
        var sCalFilter = React.useState('')
        var calFilter = sCalFilter[0]
        var setCalFilter = sCalFilter[1]
        var sLoading = React.useState(!seed)
        var loading = sLoading[0]
        var setLoading = sLoading[1]
        var sErr = React.useState(null)
        var err = sErr[0]
        var setErr = sErr[1]
        var sNotice = React.useState(null)
        var notice = sNotice[0]
        var setNotice = sNotice[1]
        var sEditor = React.useState(null)
        var editor = sEditor[0]
        var setEditor = sEditor[1]

        var alive = React.useRef(true)
        var seqRef = React.useRef(0)
        var lastRefreshKey = React.useRef(props.refreshKey)

        React.useEffect(function () {
          alive.current = true
          return function () {
            alive.current = false
          }
        }, [])

        var range = React.useMemo(
          function () {
            if (view === 'agenda') {
              var from = startOfDay(new Date())
              return { start: from, end: addDays(from, 30) }
            }
            return monthGridRange(cursor)
          },
          [view, cursor],
        )

        function loadAll(force) {
          var seq = seqRef.current + 1
          seqRef.current = seq
          if (force || events.length === 0) setLoading(true)
          if (props.onBusy) props.onBusy(true)
          setErr(null)

          return api('calendar', 'status')
            .then(function (st) {
              if (!alive.current || seq !== seqRef.current) return null
              setStatus(function (prev) {
                return sameOrPrev(prev, st)
              })
              viewCache.calendar = Object.assign({}, viewCache.calendar || {}, { status: st })
              if (!st.configured || !st.hasPassword) {
                setEvents([])
                setNotice(null)
                return null
              }
              return api('calendar', force ? 'refresh' : 'events', {
                start: range.start.getTime(),
                end: range.end.getTime(),
              }).then(function (res) {
                if (!alive.current || seq !== seqRef.current) return
                var list = res.events || []
                setEvents(function (prev) {
                  return sameOrPrev(prev, list)
                })
                if (res.calendars) {
                  setCalendars(function (prev) {
                    return sameOrPrev(prev, res.calendars)
                  })
                }
                viewCache.calendar = Object.assign({}, viewCache.calendar || {}, {
                  events: list,
                  rangeKey: rangeKeyOf(range),
                  calendars: res.calendars || calendars,
                })
                if (res.fromCache) setNotice(res.warning || t('cacheFallback'))
                else if (res.sync && res.sync.ok === false) setNotice(res.sync.error || t('cacheFallback'))
                else setNotice(null)
                if (res.errors && res.errors.length > 0) {
                  setErr(
                    res.errors
                      .map(function (it) {
                        return calendarNameOf(it) + ': ' + it.error
                      })
                      .join(' · '),
                  )
                }
              })
            })
            .catch(function (e) {
              if (alive.current && seq === seqRef.current) setErr(errorText(e))
            })
            .then(function () {
              if (alive.current && seq === seqRef.current) {
                setLoading(false)
                if (props.onBusy) props.onBusy(false)
              }
            })
        }

        React.useEffect(function () {
          var isManual = props.refreshKey !== lastRefreshKey.current && props.manualRefresh
          lastRefreshKey.current = props.refreshKey
          loadAll(Boolean(isManual))
        }, [range.start.getTime(), range.end.getTime(), props.refreshKey])

        var filteredEvents = React.useMemo(
          function () {
            if (!calFilter) return events
            return events.filter(function (ev) {
              return calendarNameOf(ev) === calFilter
            })
          },
          [events, calFilter],
        )

        var byDay = React.useMemo(
          function () {
            return groupByDay(filteredEvents)
          },
          [filteredEvents],
        )

        if (status && (!status.configured || !status.hasPassword)) {
          return h(
            'div',
            { className: 'ph-empty-card' },
            h('div', { className: 'ph-empty-title' }, t('calNotReadyTitle')),
            h('div', { className: 'ph-empty-desc' }, t('calNotReadyDesc')),
            h('button', { type: 'button', className: 'ph-btn primary', onClick: props.onOpenSettings }, t('goSettings')),
          )
        }

        var today = startOfDay(new Date())
        var selKey = dayKey(selectedDay)
        var selEvents = byDay[selKey] || []

        var upcomingEvents = filteredEvents
          .filter(function (ev) {
            return (ev.end != null ? ev.end : ev.start) >= Date.now()
          })
          .sort(function (a, b) {
            return (a.start || 0) - (b.start || 0)
          })
          .slice(0, 8)

        var cells = []
        if (view === 'month') {
          for (var i = 0; i < 42; i++) {
            cells.push(addDays(range.start, i))
          }
        }

        function renderEventRow(ev, showDate) {
        var color = (ev.calendar && ev.calendar.color) || ev.color || '#4f7cff'
          var timeStr = ev.allDay
            ? t('allDay')
            : formatTimeHM(ev.start) + (ev.end && ev.end !== ev.start ? '–' + formatTimeHM(ev.end) : '')
          var d = new Date(ev.start)
          var datePrefix = showDate ? d.getMonth() + 1 + '/' + d.getDate() + ' · ' : ''
          return h(
            'div',
            {
              key: (ev.href || ev.uid || ev.summary) + '-' + ev.start,
              className: 'ph-ev-row',
              onClick: function () {
                setEditor({ event: ev })
              },
            },
            h('span', { className: 'ph-ev-bar', style: { '--ev-color': color } }),
            h(
              'div',
              { className: 'ph-ev-body' },
              h('div', { className: 'ph-ev-title' }, ev.summary || '(无标题)'),
              h(
                'div',
                { className: 'ph-ev-meta' },
                h('span', null, datePrefix + timeStr),
                calendarNameOf(ev) ? h('span', null, calendarNameOf(ev)) : null,
                ev.location ? h('span', null, ev.location) : null,
              ),
            ),
          )
        }

        var weekdays = t('weekdays')
        var selTitle = t('dayLabel', {
          month: selectedDay.getMonth() + 1,
          day: selectedDay.getDate(),
          wd: weekdays[selectedDay.getDay()],
        })

        return h(
          'div',
          { className: 'ph-cal-wrap' },
          err ? h('div', { className: 'ph-alert err' }, err) : null,
          notice ? h('div', { className: 'ph-alert warn' }, notice) : null,

          // 顶部工具栏
          h(
            'div',
            { className: 'ph-cal-bar' },
            h(
              'div',
              { className: 'ph-cal-nav' },
              view === 'month'
                ? h(
                    React.Fragment,
                    null,
                    h(
                      'button',
                      {
                        type: 'button',
                        className: 'ph-iconbtn sm',
                        onClick: function () {
                          setCursor(addMonths(cursor, -1))
                        },
                      },
                      h(IconChevron, { dir: 'left' }),
                    ),
                    h(
                      'button',
                      {
                        type: 'button',
                        className: 'ph-btn sm',
                        onClick: function () {
                          var now = new Date()
                          setCursor(now)
                          setSelectedDay(now)
                        },
                      },
                      t('today'),
                    ),
                    h(
                      'button',
                      {
                        type: 'button',
                        className: 'ph-iconbtn sm',
                        onClick: function () {
                          setCursor(addMonths(cursor, 1))
                        },
                      },
                      h(IconChevron, { dir: 'right' }),
                    ),
                    h(
                      'span',
                      { className: 'ph-cal-month' },
                      t('monthLabel', { year: cursor.getFullYear(), month: cursor.getMonth() + 1 }),
                    ),
                  )
                : h('span', { className: 'ph-cal-month', style: { textAlign: 'left' } }, t('upcoming')),
              loading ? h('span', { className: 'ph-muted' }, t('syncing')) : null,
            ),
            h(
              'div',
              { style: { display: 'flex', alignItems: 'center', gap: '12px', flexWrap: 'wrap' } },
              calendars.length > 1
                ? h(
                    'div',
                    { className: 'ph-cal-chips' },
                    h(
                      'button',
                      {
                        type: 'button',
                        className: 'ph-chip' + (!calFilter ? ' active' : ''),
                        onClick: function () {
                          setCalFilter('')
                        },
                      },
                      t('allCalendars'),
                    ),
                    calendars.map(function (c) {
                      return h(
                        'button',
                        {
                          key: c.name,
                          type: 'button',
                          className: 'ph-chip' + (calFilter === c.name ? ' active' : ''),
                          onClick: function () {
                            setCalFilter(calFilter === c.name ? '' : c.name)
                          },
                        },
                        h('span', { className: 'ph-chip-dot', style: { background: c.color || '#4f7cff' } }),
                        c.name,
                      )
                    }),
                  )
                : null,
              h(
                'div',
                { className: 'ph-seg' },
                h(
                  'button',
                  {
                    type: 'button',
                    className: 'ph-seg-btn' + (view === 'month' ? ' active' : ''),
                    onClick: function () {
                      setView('month')
                    },
                  },
                  t('monthView'),
                ),
                h(
                  'button',
                  {
                    type: 'button',
                    className: 'ph-seg-btn' + (view === 'agenda' ? ' active' : ''),
                    onClick: function () {
                      setView('agenda')
                    },
                  },
                  t('agendaView'),
                ),
              ),
              h(
                'button',
                {
                  type: 'button',
                  className: 'ph-btn primary sm',
                  onClick: function () {
                    setEditor({ seedDay: selectedDay })
                  },
                },
                h(IconPlus, null),
                t('newEvent'),
              ),
            ),
          ),

          // 主视图：月视图或列表视图
          view === 'month'
            ? h(
                'div',
                { className: 'ph-cal-main' },
                h(
                  'div',
                  { className: 'ph-grid-card' },
                  h(
                    'div',
                    { className: 'ph-weekdays' },
                    weekdays.map(function (w, idx) {
                      return h('div', { key: idx, className: 'ph-wd' }, w)
                    }),
                  ),
                  h(
                    'div',
                    { className: 'ph-grid' },
                    cells.map(function (day) {
                      var k = dayKey(day)
                      var list = byDay[k] || []
                      var isToday = sameDay(day, today)
                      var isSel = sameDay(day, selectedDay)
                      var isOther = day.getMonth() !== cursor.getMonth()
                      var cls =
                        'ph-cell' +
                        (isToday ? ' today' : '') +
                        (isSel ? ' selected' : '') +
                        (isOther ? ' other' : '')
                      var visible = list.slice(0, 3)
                      var extra = list.length - visible.length
                      return h(
                        'div',
                        {
                          key: k,
                          className: cls,
                          onClick: function () {
                            setSelectedDay(day)
                          },
                          onDoubleClick: function () {
                            setSelectedDay(day)
                            setEditor({ seedDay: day })
                          },
                        },
                        h('div', { className: 'ph-dayhead' }, h('span', { className: 'ph-daynum' }, String(day.getDate()))),
                        h(
                          'div',
                          { className: 'ph-cell-events' },
                          visible.map(function (ev) {
                            return h(
                              'div',
                              {
                                key: (ev.href || ev.uid || ev.summary) + '-' + ev.start,
                                className: 'ph-ev-pill',
        style: { '--ev-color': (ev.calendar && ev.calendar.color) || ev.color || '#4f7cff' },
                                title: ev.summary || '',
                                onClick: function (e) {
                                  e.stopPropagation()
                                  setSelectedDay(day)
                                  setEditor({ event: ev })
                                },
                              },
                              !ev.allDay ? h('span', { className: 'ph-ev-time' }, formatTimeHM(ev.start)) : null,
                              h('span', { style: { overflow: 'hidden', textOverflow: 'ellipsis' } }, ev.summary || ''),
                            )
                          }),
                          extra > 0 ? h('div', { className: 'ph-ev-more' }, t('moreEvents', { count: extra })) : null,
                        ),
                      )
                    }),
                  ),
                ),

                // 右侧双卡片
                h(
                  'div',
                  { className: 'ph-cal-side' },
                  h(
                    'div',
                    { className: 'ph-card' },
                    h(
                      'div',
                      { className: 'ph-card-head' },
                      h(
                        'div',
                        { className: 'ph-card-title' },
                        selTitle,
                        sameDay(selectedDay, today) ? h('span', { className: 'ph-pill' }, t('today')) : null,
                      ),
                      h(
                        'button',
                        {
                          type: 'button',
                          className: 'ph-iconbtn sm',
                          title: t('newEvent'),
                          onClick: function () {
                            setEditor({ seedDay: selectedDay })
                          },
                        },
                        h(IconPlus, null),
                      ),
                    ),
                    h(
                      'div',
                      { className: 'ph-side-list' },
                      selEvents.length > 0
                        ? selEvents.map(function (ev) {
                            return renderEventRow(ev, false)
                          })
                        : h(
                            'div',
                            { className: 'ph-side-empty' },
                            h('span', null, t('noDayEvents')),
                            h(
                              'button',
                              {
                                type: 'button',
                                className: 'ph-btn sm ghost',
                                onClick: function () {
                                  setEditor({ seedDay: selectedDay })
                                },
                              },
                              h(IconPlus, null),
                              t('newEvent'),
                            ),
                          ),
                    ),
                  ),
                  h(
                    'div',
                    { className: 'ph-card' },
                    h('div', { className: 'ph-card-head' }, h('div', { className: 'ph-card-title' }, t('upcoming'))),
                    h(
                      'div',
                      { className: 'ph-side-list' },
                      upcomingEvents.length > 0
                        ? upcomingEvents.map(function (ev) {
                            return renderEventRow(ev, true)
                          })
                        : h('div', { className: 'ph-side-empty' }, t('noUpcoming')),
                    ),
                  ),
                ),
              )
            : h(
                'div',
                { className: 'ph-agenda-scroll' },
                (function () {
                  var keys = Object.keys(byDay).sort()
                  if (keys.length === 0) {
                    return h('div', { className: 'ph-empty-card' }, h('div', { className: 'ph-muted' }, t('noAgenda')))
                  }
                  return keys.map(function (k) {
                    var parts = k.split('-')
                    var d = new Date(Number(parts[0]), Number(parts[1]) - 1, Number(parts[2]))
                    return h(
                      'div',
                      { key: k, className: 'ph-agenda-day' },
                      h(
                        'div',
                        { className: 'ph-agenda-head' },
                        t('dayLabel', { month: d.getMonth() + 1, day: d.getDate(), wd: weekdays[d.getDay()] }),
                        sameDay(d, today) ? h('span', { className: 'ph-pill' }, t('today')) : null,
                      ),
                      byDay[k].map(function (ev) {
                        return renderEventRow(ev, false)
                      }),
                    )
                  })
                })(),
              ),

          editor
            ? h(EventModal, {
                event: editor.event,
                seedDay: editor.seedDay || selectedDay,
                calendars: calendars,
                defaultCalendar: status && status.defaultCalendar,
                onClose: function () {
                  setEditor(null)
                },
                onSaved: function () {
                  setEditor(null)
                  loadAll(true)
                },
              })
            : null,
        )
      }

      // ------------------------------------------------------------ 待办视图

      function TodoView(props) {
        var sData = React.useState(viewCache.todos)
        var data = sData[0]
        var setData = sData[1]
        var sDraft = React.useState('')
        var draft = sDraft[0]
        var setDraft = sDraft[1]
        var sEditIdx = React.useState(-1)
        var editIdx = sEditIdx[0]
        var setEditIdx = sEditIdx[1]
        var sEditText = React.useState('')
        var editText = sEditText[0]
        var setEditText = sEditText[1]
        var sShowDone = React.useState(false)
        var showDone = sShowDone[0]
        var setShowDone = sShowDone[1]
        var sDelKey = React.useState('')
        var delKey = sDelKey[0]
        var setDelKey = sDelKey[1]
        var sErr = React.useState(null)
        var err = sErr[0]
        var setErr = sErr[1]
        var sBusy = React.useState(false)
        var busy = sBusy[0]
        var setBusy = sBusy[1]

        var alive = React.useRef(true)
        var delTimer = React.useRef(null)

        React.useEffect(function () {
          alive.current = true
          return function () {
            alive.current = false
            if (delTimer.current) clearTimeout(delTimer.current)
          }
        }, [])

        function applyData(res) {
          if (!alive.current) return
          viewCache.todos = res
          setData(function (prev) {
            return sameOrPrev(prev, res)
          })
        }

        function load() {
          if (props.onBusy) props.onBusy(true)
          setErr(null)
          return api('todo', 'list')
            .then(applyData)
            .catch(function (e) {
              if (alive.current) setErr(errorText(e))
            })
            .then(function () {
              if (alive.current && props.onBusy) props.onBusy(false)
            })
        }

        React.useEffect(function () {
          if (props.configured) load()
        }, [props.configured, props.refreshKey])

        if (!props.configured) {
          return h(
            'div',
            { className: 'ph-empty-card' },
            h('div', { className: 'ph-empty-title' }, t('todoNotReadyTitle')),
            h('div', { className: 'ph-empty-desc' }, t('todoNotReadyDesc')),
            h('button', { type: 'button', className: 'ph-btn primary', onClick: props.onOpenSettings }, t('goSettings')),
          )
        }

        function addTodo() {
          var text = String(draft || '').trim()
          if (!text || busy) return
          setBusy(true)
          setErr(null)
          api('todo', 'create', { text: text, position: 'top' })
            .then(function (res) {
              applyData(res)
              if (alive.current) setDraft('')
            })
            .catch(function (e) {
              if (alive.current) setErr(errorText(e))
            })
            .then(function () {
              if (alive.current) setBusy(false)
            })
        }

        function toggleTodo(task) {
          if (busy) return
          setErr(null)
          api('todo', 'toggle', { index: task.index, done: !task.done, expect: task.text })
            .then(applyData)
            .catch(function (e) {
              if (alive.current) setErr(errorText(e))
            })
        }

        function saveEdit(task) {
          var val = String(editText || '').trim()
          if (!val) {
            setEditIdx(-1)
            return
          }
          if (val === task.text) {
            setEditIdx(-1)
            return
          }
          setBusy(true)
          api('todo', 'update', { index: task.index, text: val, expect: task.text })
            .then(function (res) {
              applyData(res)
              if (alive.current) setEditIdx(-1)
            })
            .catch(function (e) {
              if (alive.current) setErr(errorText(e))
            })
            .then(function () {
              if (alive.current) setBusy(false)
            })
        }

        function deleteTodo(task) {
          var key = task.index + ':' + task.text
          if (delKey !== key) {
            setDelKey(key)
            if (delTimer.current) clearTimeout(delTimer.current)
            delTimer.current = setTimeout(function () {
              setDelKey('')
            }, 3500)
            return
          }
          setDelKey('')
          api('todo', 'delete', { index: task.index, expect: task.text })
            .then(applyData)
            .catch(function (e) {
              if (alive.current) setErr(errorText(e))
            })
        }

        var items = (data && (data.tasks || data.items)) || []
        var openItems = items.filter(function (it) {
          return !it.done
        })
        var doneItems = items.filter(function (it) {
          return it.done
        })

        function renderRow(task) {
          var key = task.index + ':' + task.text
          var isEditing = editIdx === task.index
          var confirming = delKey === key
          return h(
            'div',
            { key: key, className: 'ph-todo-row' + (task.done ? ' done' : '') + (confirming ? ' confirming' : '') },
            h(
              'button',
              {
                type: 'button',
                className: 'ph-check' + (task.done ? ' on' : ''),
                onClick: function () {
                  toggleTodo(task)
                },
              },
              task.done ? h(IconCheck, null) : null,
            ),
            isEditing
              ? h('input', {
                  className: 'ph-input',
                  autoFocus: true,
                  value: editText,
                  onChange: function (e) {
                    setEditText(e.target.value)
                  },
                  onBlur: function () {
                    saveEdit(task)
                  },
                  onKeyDown: function (e) {
                    if (e.isComposing || (e.nativeEvent && e.nativeEvent.isComposing)) return
                    if (e.key === 'Enter') saveEdit(task)
                    if (e.key === 'Escape') setEditIdx(-1)
                  },
                })
              : h(
                  'div',
                  {
                    className: 'ph-todo-text',
                    onDoubleClick: function () {
                      setEditIdx(task.index)
                      setEditText(task.text)
                    },
                  },
                  task.text,
                ),
            !isEditing
              ? h(
                  'div',
                  { className: 'ph-row-ops' },
                  h(
                    'button',
                    {
                      type: 'button',
                      className: 'ph-iconbtn sm',
                      title: t('edit'),
                      onClick: function () {
                        setEditIdx(task.index)
                        setEditText(task.text)
                      },
                    },
                    h(IconEdit, null),
                  ),
                  confirming
                    ? h(
                        'button',
                        {
                          type: 'button',
                          className: 'ph-btn sm danger',
                          onClick: function () {
                            deleteTodo(task)
                          },
                        },
                        t('confirmDel'),
                      )
                    : h(
                        'button',
                        {
                          type: 'button',
                          className: 'ph-iconbtn sm',
                          title: t('del'),
                          onClick: function () {
                            deleteTodo(task)
                          },
                        },
                        h(IconTrash, null),
                      ),
                )
              : null,
          )
        }

        return h(
          'div',
          { className: 'ph-todo-wrap' },
          err ? h('div', { className: 'ph-alert err' }, err) : null,
          h(
            'div',
            { className: 'ph-composer' },
            h('input', {
              className: 'ph-input',
              placeholder: t('todoPlaceholder'),
              value: draft,
              onChange: function (e) {
                setDraft(e.target.value)
              },
            onKeyDown: function (e) {
              if (e.isComposing || (e.nativeEvent && e.nativeEvent.isComposing)) return
              if (e.key === 'Enter') addTodo()
            },
            }),
            h(
              'button',
              { type: 'button', className: 'ph-btn primary sm', disabled: busy || !draft.trim(), onClick: addTodo },
              h(IconPlus, null),
              t('todoAdd'),
            ),
          ),
          h(
            'div',
            { className: 'ph-card' },
            h(
              'div',
              { className: 'ph-card-head' },
              h('div', { className: 'ph-card-title' }, t('todoOpen'), h('span', { className: 'ph-pill' }, String(openItems.length))),
            ),
            h(
              'div',
              { className: 'ph-todo-list' },
              openItems.length > 0
                ? openItems.map(renderRow)
                : h('div', { className: 'ph-side-empty' }, data ? t('todoEmpty') : t('loading')),
            ),
          ),
          doneItems.length > 0
            ? h(
                'div',
                { className: 'ph-card' },
                h(
                  'div',
                  {
                    className: 'ph-card-head',
                    style: { cursor: 'pointer' },
                    onClick: function () {
                      setShowDone(!showDone)
                    },
                  },
                  h(
                    'div',
                    { className: 'ph-card-title' },
                    h(IconChevron, { dir: showDone ? 'down' : 'right' }),
                    t('todoDone'),
                    h('span', { className: 'ph-pill' }, String(doneItems.length)),
                  ),
                ),
                showDone ? h('div', { className: 'ph-todo-list' }, doneItems.map(renderRow)) : null,
              )
            : null,
        )
      }

      // ------------------------------------------------------------ 轻量 Markdown 渲染（零依赖）

      function MdImage(props) {
        var src = String(props.src || '').trim()
        var blocked = /^(data:|https?:|blob:)/i.test(src)
        var s = React.useState({ phase: blocked ? 'blocked' : 'loading', url: '' })
        var st = s[0]
        var setSt = s[1]

        React.useEffect(function () {
          if (blocked || !src) return
          var active = true
          api('favorite', 'asset', { path: src, base: props.base || '' })
            .then(function (d) {
              if (active && d && d.dataUrl) setSt({ phase: 'ok', url: d.dataUrl })
              else if (active) setSt({ phase: 'err', url: '' })
            })
            .catch(function () {
              if (active) setSt({ phase: 'err', url: '' })
            })
          return function () {
            active = false
          }
        }, [src, props.base, blocked])

        if (st.phase === 'ok') return h('img', { src: st.url, alt: props.alt || '' })
        if (st.phase === 'blocked') return h('span', { className: 'ph-muted' }, t('favImgBlocked', { src: src }))
        if (st.phase === 'err') return h('span', { className: 'ph-muted' }, t('favImgFail', { src: src }))
        return h('span', { className: 'ph-muted' }, t('loading'))
      }

      function renderMdInline(text, base) {
        var out = []
        var str = String(text || '')
        var re = /!\[([^\]]*)\]\(([^)]+)\)|\[([^\]]+)\]\((https?:\/\/[^)]+)\)|`([^`]+)`|\*\*([^*]+)\*\*|\*([^*]+)\*/g
        var last = 0
        var m
        var idx = 0
        while ((m = re.exec(str)) !== null) {
          if (m.index > last) out.push(str.slice(last, m.index))
          if (m[2] !== undefined) {
            out.push(h(MdImage, { key: 'i' + idx++, alt: m[1], src: m[2], base: base }))
          } else if (m[4] !== undefined) {
            out.push(h('a', { key: 'a' + idx++, href: m[4], target: '_blank', rel: 'noreferrer' }, m[3]))
          } else if (m[5] !== undefined) {
            out.push(h('code', { key: 'c' + idx++ }, m[5]))
          } else if (m[6] !== undefined) {
            out.push(h('strong', { key: 'b' + idx++ }, m[6]))
          } else if (m[7] !== undefined) {
            out.push(h('em', { key: 'e' + idx++ }, m[7]))
          }
          last = re.lastIndex
        }
        if (last < str.length) out.push(str.slice(last))
        return out
      }

      function renderMarkdown(raw, base) {
        var text = String(raw || '').replace(/^---\r?\n[\s\S]*?\r?\n---\r?\n?/, '')
        var lines = text.split(/\r?\n/)
        var nodes = []
        var i = 0
        var key = 0

        while (i < lines.length) {
          var line = lines[i]
          if (!line.trim()) {
            i++
            continue
          }
          if (/^```/.test(line.trim())) {
            var codeLines = []
            i++
            while (i < lines.length && !/^```/.test(lines[i].trim())) {
              codeLines.push(lines[i])
              i++
            }
            i++
            nodes.push(h('pre', { key: key++ }, h('code', null, codeLines.join('\n'))))
            continue
          }
          var hm = /^(#{1,3})\s+(.+)$/.exec(line)
          if (hm) {
            nodes.push(h('h' + hm[1].length, { key: key++ }, renderMdInline(hm[2], base)))
            i++
            continue
          }
          if (/^>\s?/.test(line)) {
            var q = []
            while (i < lines.length && /^>\s?/.test(lines[i])) {
              q.push(lines[i].replace(/^>\s?/, ''))
              i++
            }
            nodes.push(h('blockquote', { key: key++ }, renderMdInline(q.join(' '), base)))
            continue
          }
          if (/^[-*+]\s+/.test(line)) {
            var ul = []
            while (i < lines.length && /^[-*+]\s+/.test(lines[i])) {
              ul.push(h('li', { key: ul.length }, renderMdInline(lines[i].replace(/^[-*+]\s+/, ''), base)))
              i++
            }
            nodes.push(h('ul', { key: key++ }, ul))
            continue
          }
          if (/^\d+\.\s+/.test(line)) {
            var ol = []
            while (i < lines.length && /^\d+\.\s+/.test(lines[i])) {
              ol.push(h('li', { key: ol.length }, renderMdInline(lines[i].replace(/^\d+\.\s+/, ''), base)))
              i++
            }
            nodes.push(h('ol', { key: key++ }, ol))
            continue
          }
          var para = []
          while (
            i < lines.length &&
            lines[i].trim() &&
            !/^(#{1,3}\s|```|>\s?|[-*+]\s|\d+\.\s)/.test(lines[i])
          ) {
            para.push(lines[i])
            i++
          }
          nodes.push(h('p', { key: key++ }, renderMdInline(para.join(' '), base)))
        }
        return nodes
      }

      // ------------------------------------------------------------ 收藏视图

      function FavoritesView(props) {
        var sList = React.useState(viewCache.favorites)
        var list = sList[0]
        var setList = sList[1]
        var sQuery = React.useState('')
        var query = sQuery[0]
        var setQuery = sQuery[1]
        var sApplied = React.useState('')
        var applied = sApplied[0]
        var setApplied = sApplied[1]
        var sSelected = React.useState(null)
        var selected = sSelected[0]
        var setSelected = sSelected[1]
        var sContent = React.useState('')
        var content = sContent[0]
        var setContent = sContent[1]
        var sEditing = React.useState(false)
        var editing = sEditing[0]
        var setEditing = sEditing[1]
        var sDirty = React.useState(false)
        var dirty = sDirty[0]
        var setDirty = sDirty[1]
        var sCreating = React.useState(false)
        var creating = sCreating[0]
        var setCreating = sCreating[1]
        var sNewTitle = React.useState('')
        var newTitle = sNewTitle[0]
        var setNewTitle = sNewTitle[1]
        var sErr = React.useState(null)
        var err = sErr[0]
        var setErr = sErr[1]
        var sBusy = React.useState(false)
        var busy = sBusy[0]
        var setBusy = sBusy[1]
        var delConfirm = useTimedConfirm(3500)
        var discardConfirm = useTimedConfirm(3500)
        var pendingSwitch = React.useRef(null)

        var alive = React.useRef(true)
        React.useEffect(function () {
          alive.current = true
          return function () {
            alive.current = false
          }
        }, [])

        React.useEffect(function () {
          var id = setTimeout(function () {
            setApplied(query)
          }, 260)
          return function () {
            clearTimeout(id)
          }
        }, [query])

        function loadList(q) {
          if (props.onBusy) props.onBusy(true)
          setErr(null)
          var term = q !== undefined ? q : applied
          return api('favorite', 'list', { query: term })
            .then(function (res) {
              if (!alive.current) return
              if (!term) viewCache.favorites = res
              setList(function (prev) {
                return sameOrPrev(prev, res)
              })
              var items = (res && res.items) || []
              if (!selected && items.length > 0) openItem(items[0], true)
            })
            .catch(function (e) {
              if (alive.current) setErr(errorText(e))
            })
            .then(function () {
              if (alive.current && props.onBusy) props.onBusy(false)
            })
        }

        React.useEffect(function () {
          if (props.configured) loadList(applied)
        }, [props.configured, applied, props.refreshKey])

        function openItem(item, skipDirtyCheck) {
          if (!item) return
          if (!skipDirtyCheck && editing && dirty) {
            if (!discardConfirm[0] || pendingSwitch.current !== item.path) {
              pendingSwitch.current = item.path
              discardConfirm[1]()
              return
            }
            discardConfirm[2]()
          }
          delConfirm[2]()
          setErr(null)
          api('favorite', 'read', { path: item.path })
            .then(function (res) {
              if (!alive.current) return
              setSelected(res)
              setContent(res.content || '')
              setEditing(false)
              setDirty(false)
            })
            .catch(function (e) {
              if (alive.current) setErr(errorText(e))
            })
        }

        function saveCurrent() {
          if (!selected || busy) return
          setBusy(true)
          setErr(null)
          api('favorite', 'update', { path: selected.path, content: content })
            .then(function (res) {
              if (!alive.current) return
              setSelected(Object.assign({}, selected, { content: content, mtimeMs: res.mtimeMs || Date.now() }))
              setEditing(false)
              setDirty(false)
              loadList(applied)
            })
            .catch(function (e) {
              if (alive.current) setErr(errorText(e))
            })
            .then(function () {
              if (alive.current) setBusy(false)
            })
        }

        function deleteCurrent() {
          if (!selected || busy) return
          if (!delConfirm[0]) {
            delConfirm[1]()
            return
          }
          delConfirm[2]()
          setBusy(true)
          api('favorite', 'delete', { path: selected.path })
            .then(function () {
              if (!alive.current) return
              setSelected(null)
              setContent('')
              setEditing(false)
              setDirty(false)
              loadList(applied)
            })
            .catch(function (e) {
              if (alive.current) setErr(errorText(e))
            })
            .then(function () {
              if (alive.current) setBusy(false)
            })
        }

        function createNew() {
          var title = String(newTitle || '').trim()
          if (!title || busy) return
          setBusy(true)
          setErr(null)
          api('favorite', 'create', { title: title })
            .then(function (res) {
              setCreating(false)
              setNewTitle('')
              loadList(applied)
              if (res && res.created) {
                return api('favorite', 'read', { path: res.created }).then(function (doc) {
                  if (!alive.current) return
                  setSelected(doc)
                  setContent(doc.content || '')
                  setEditing(true)
                  setDirty(false)
                })
              }
            })
            .catch(function (e) {
              if (alive.current) setErr(errorText(e))
            })
            .then(function () {
              if (alive.current) setBusy(false)
            })
        }

        if (!props.configured) {
          return h(
            'div',
            { className: 'ph-empty-card' },
            h('div', { className: 'ph-empty-title' }, t('todoNotReadyTitle')),
            h('div', { className: 'ph-empty-desc' }, t('todoNotReadyDesc')),
            h('button', { type: 'button', className: 'ph-btn primary', onClick: props.onOpenSettings }, t('goSettings')),
          )
        }

        var items = (list && list.items) || []

        return h(
          'div',
          { className: 'ph-fav-wrap' },
          // 左栏列表
          h(
            'div',
            { className: 'ph-fav-list-card' },
            h(
              'div',
              { className: 'ph-fav-toolbar' },
              h(
                'div',
                { className: 'ph-search-box' },
                h('span', { className: 'ph-search-ico' }, h(IconSearch, null)),
                h('input', {
                  className: 'ph-input',
                  placeholder: t('favSearch'),
                  value: query,
                  onChange: function (e) {
                    setQuery(e.target.value)
                  },
                }),
              ),
              h(
                'button',
                {
                  type: 'button',
                  className: 'ph-btn sm primary',
                  onClick: function () {
                    setCreating(!creating)
                  },
                },
                h(IconPlus, null),
              ),
            ),
            creating
              ? h(
                  'div',
                  { className: 'ph-fav-toolbar', style: { background: 'var(--ph-surface-2)' } },
                  h('input', {
                    className: 'ph-input',
                    autoFocus: true,
                    placeholder: t('favNewPlaceholder'),
                    value: newTitle,
                    onChange: function (e) {
                      setNewTitle(e.target.value)
                    },
          onKeyDown: function (e) {
            if (e.isComposing || (e.nativeEvent && e.nativeEvent.isComposing)) return
            if (e.key === 'Enter') createNew()
            if (e.key === 'Escape') setCreating(false)
          },
                  }),
                  h('button', { type: 'button', className: 'ph-btn sm primary', disabled: busy, onClick: createNew }, t('favCreate')),
                )
              : null,
            h(
              'div',
              { className: 'ph-fav-items' },
              items.length > 0
                ? items.map(function (it) {
                    var active = selected && selected.path === it.path
                    return h(
                      'div',
                      {
                        key: it.path,
                        className: 'ph-fav-item' + (active ? ' active' : ''),
                        onClick: function () {
                          openItem(it, false)
                        },
                      },
                      h('div', { className: 'ph-fav-item-title' }, it.title || it.path),
                      h('div', { className: 'ph-fav-item-meta' }, it.path),
                    )
                  })
                : h('div', { className: 'ph-side-empty' }, list ? (applied ? t('favEmptySearch') : t('favEmpty')) : t('loading')),
            ),
          ),

          // 右栏详情
          h(
            'div',
            { className: 'ph-fav-detail-card' },
            err ? h('div', { className: 'ph-alert err', style: { margin: '15px 18px 0' } }, err) : null,
            discardConfirm[0]
              ? h('div', { className: 'ph-alert warn', style: { margin: '15px 18px 0' } }, t('favDiscardPrompt'))
              : null,
            selected
              ? h(
                  React.Fragment,
                  null,
                  h(
                    'div',
                    { className: 'ph-card-head' },
                    h(
                      'div',
                      { className: 'ph-card-title', style: { minWidth: 0, overflow: 'hidden' } },
                      h('span', { style: { overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, selected.title || selected.path),
                      editing && dirty ? h('span', { className: 'ph-pill warn' }, t('favUnsaved')) : null,
                    ),
                    h(
                      'div',
                      { style: { display: 'flex', alignItems: 'center', gap: '9px', flex: 'none' } },
                      editing
                        ? h(
                            React.Fragment,
                            null,
                            h(
                              'button',
                              {
                                type: 'button',
                                className: 'ph-btn sm',
                                disabled: busy,
                                onClick: function () {
                                  setContent(selected.content || '')
                                  setEditing(false)
                                  setDirty(false)
                                },
                              },
                              t('cancel'),
                            ),
                            h(
                              'button',
                              { type: 'button', className: 'ph-btn sm primary', disabled: busy, onClick: saveCurrent },
                              busy ? t('saving') : t('save'),
                            ),
                          )
                        : h(
                            React.Fragment,
                            null,
                            h(
                              'button',
                              {
                                type: 'button',
                                className: 'ph-btn sm',
                                onClick: function () {
                                  setEditing(true)
                                },
                              },
                              h(IconEdit, null),
                              t('edit'),
                            ),
                            h(
                              'button',
                              { type: 'button', className: 'ph-btn sm danger', disabled: busy, onClick: deleteCurrent },
                              delConfirm[0] ? t('confirmDel') : t('del'),
                            ),
                          ),
                    ),
                  ),
                  h(
                    'div',
                    { className: 'ph-fav-editor-area' },
                    editing
                      ? h('textarea', {
                          className: 'ph-md-edit',
                          value: content,
                          onChange: function (e) {
                            setContent(e.target.value)
                            setDirty(e.target.value !== (selected.content || ''))
                          },
                        })
                      : h('div', { className: 'ph-md-view' }, renderMarkdown(content, selected.path)),
                  ),
                )
              : h('div', { className: 'ph-side-empty' }, t('favSelectHint')),
          ),
        )
      }

      // ------------------------------------------------------------ 联系人视图

      function ContactsView(props) {
        var seed = viewCache.contacts
        var sStatus = React.useState(viewCache.calendar ? viewCache.calendar.status : null)
        var status = sStatus[0]
        var setStatus = sStatus[1]
        var sList = React.useState(seed)
        var list = sList[0]
        var setList = sList[1]
        var sQuery = React.useState('')
        var query = sQuery[0]
        var setQuery = sQuery[1]
        var sErr = React.useState(null)
        var err = sErr[0]
        var setErr = sErr[1]
        var sModal = React.useState(null)
        var modal = sModal[0]
        var setModal = sModal[1]

        var alive = React.useRef(true)
        React.useEffect(function () {
          alive.current = true
          return function () {
            alive.current = false
          }
        }, [])

        function load() {
          if (props.onBusy) props.onBusy(true)
          setErr(null)
          return api('calendar', 'status')
            .then(function (st) {
              if (!alive.current) return null
              setStatus(st)
              if (!st.configured || !st.hasPassword) return null
              return api('calendar', 'contact-list', {}).then(function (res) {
                if (!alive.current) return
                var items = (res && res.contacts) || []
                viewCache.contacts = items
                setList(function (prev) {
                  return sameOrPrev(prev, items)
                })
              })
            })
            .catch(function (e) {
              if (alive.current) setErr(errorText(e))
            })
            .then(function () {
              if (alive.current && props.onBusy) props.onBusy(false)
            })
        }

        React.useEffect(function () {
          load()
        }, [props.refreshKey])

        if (status && (!status.configured || !status.hasPassword)) {
          return h(
            'div',
            { className: 'ph-empty-card' },
            h('div', { className: 'ph-empty-title' }, t('contactNotReadyTitle')),
            h('div', { className: 'ph-empty-desc' }, t('contactNotReadyDesc')),
            h('button', { type: 'button', className: 'ph-btn primary', onClick: props.onOpenSettings }, t('goSettings')),
          )
        }

        var needle = String(query || '').trim().toLowerCase()
        var items = (list || []).filter(function (c) {
          if (!needle) return true
          var hay = [c.fn, c.bday, contactValues(c.phones).join(' '), contactValues(c.emails).join(' '), c.note].join(' ').toLowerCase()
          return hay.indexOf(needle) >= 0
        })

        return h(
          'div',
          { className: 'ph-contact-wrap' },
          err ? h('div', { className: 'ph-alert err' }, err) : null,
          h(
            'div',
            { className: 'ph-contact-bar' },
            h(
              'div',
              { className: 'ph-search-box' },
              h('span', { className: 'ph-search-ico' }, h(IconSearch, null)),
              h('input', {
                className: 'ph-input',
                placeholder: t('contactSearch'),
                value: query,
                onChange: function (e) {
                  setQuery(e.target.value)
                },
              }),
            ),
            h(
              'button',
              {
                type: 'button',
                className: 'ph-btn primary sm',
                onClick: function () {
                  setModal({ mode: 'create' })
                },
              },
              h(IconPlus, null),
              t('contactNew'),
            ),
          ),
          items.length > 0
            ? h(
                'div',
                { className: 'ph-contact-grid' },
                items.map(function (c) {
                  var initial = String(c.fn || '?').trim().slice(0, 1).toUpperCase()
                  var line1 = [c.bday ? '🎂 ' + formatBirthday(c.bday) : '', contactValues(c.phones)[0] || '']
                    .filter(Boolean)
                    .join(' · ')
                  var bookLabel = c.book && typeof c.book === 'object' ? c.book.name || c.book.href : c.book
                  var line2 = contactValues(c.emails)[0] || c.note || bookLabel || ''
                  return h(
                    'div',
                    {
                      key: c.href || c.uid || c.fn,
                      className: 'ph-contact-card',
                      onClick: function () {
                        setModal({ mode: 'edit', contact: c })
                      },
                    },
                    h('div', { className: 'ph-avatar' }, initial),
                    h(
                      'div',
                      { className: 'ph-contact-info' },
                      h('div', { className: 'ph-contact-name' }, c.fn || '(未命名)'),
                      line1 ? h('div', { className: 'ph-contact-sub' }, line1) : null,
                      line2 ? h('div', { className: 'ph-contact-sub' }, line2) : null,
                    ),
                  )
                }),
              )
            : h('div', { className: 'ph-empty-card' }, h('div', { className: 'ph-muted' }, list ? (needle ? t('contactEmptySearch') : t('contactEmpty')) : t('loading'))),
          modal
            ? h(ContactModal, {
                mode: modal.mode,
                contact: modal.contact,
                onClose: function () {
                  setModal(null)
                },
                onSaved: function () {
                  setModal(null)
                  load()
                },
              })
            : null,
        )
      }

      // ------------------------------------------------------------ 同步冲突视图

      function renderConflictSide(side, changedLines) {
        if (!side || side.exists === false) return h('div', { className: 'ph-conflict-note' }, t('conflictMissing'))
        if (side.oversized) return h('div', { className: 'ph-conflict-note' }, t('conflictOversized', { size: formatBytes(side.size) }))
        if (side.binary) return h('div', { className: 'ph-conflict-note' }, t('conflictBinary'))
        var changed = new Set(changedLines || [])
        var lines = String(side.text || '').split('\n')
        return h(
          'div',
          { className: 'ph-conflict-text' },
          lines.map(function (line, i) {
            return h(
              'div',
              { key: i, className: 'ph-conflict-line' + (changed.has(i) ? ' changed' : '') },
              h('span', { className: 'ph-conflict-lineno' }, String(i + 1)),
              h('span', { className: 'ph-conflict-linebody' }, line.length > 0 ? line : ' '),
            )
          }),
        )
      }

      function ConflictView(props) {
        var sData = React.useState(null)
        var data = sData[0]
        var setData = sData[1]
        var sBusy = React.useState('')
        var busy = sBusy[0]
        var setBusy = sBusy[1]
        var sMsg = React.useState(null)
        var msg = sMsg[0]
        var setMsg = sMsg[1]
        var sEdit = React.useState('')
        var editing = sEdit[0]
        var setEditing = sEdit[1]
        var sDraft = React.useState('')
        var draft = sDraft[0]
        var setDraft = sDraft[1]
        var sLoaded = React.useState(false)
        var loaded = sLoaded[0]
        var setLoaded = sLoaded[1]
        var sConfirm = React.useState('')
        var confirmKey = sConfirm[0]
        var setConfirmKey = sConfirm[1]
        var confirmTimer = React.useRef(null)
        var alive = React.useRef(true)

        React.useEffect(function () {
          alive.current = true
          return function () {
            alive.current = false
            if (confirmTimer.current) clearTimeout(confirmTimer.current)
          }
        }, [])

        function load() {
          return api('obsidian', 'conflicts')
            .then(function (res) {
              if (!alive.current) return
              setData(function (prev) {
                return sameOrPrev(prev, res)
              })
              setLoaded(true)
            })
            .catch(function (e) {
              if (!alive.current) return
              var txt = errorText(e)
              if (/未知 action|unknown action/i.test(txt)) txt = t('conflictHostOutdated')
              setMsg({ kind: 'err', text: txt })
              setLoaded(true)
            })
        }

        React.useEffect(function () {
          load()
        }, [props.refreshKey])

        function askOrResolve(item, mode, content) {
          var key = item.copy + ':' + mode
          if (confirmKey !== key) {
            setConfirmKey(key)
            if (confirmTimer.current) clearTimeout(confirmTimer.current)
            confirmTimer.current = setTimeout(function () {
              setConfirmKey('')
            }, 3500)
            return
          }
          setConfirmKey('')
          if (busy) return
          setBusy(item.copy)
          setMsg(null)
          api('obsidian', 'resolve-conflict', { copy: item.copy, mode: mode, content: content })
            .then(function (res) {
              var parts = [res.remaining > 0 ? t('conflictDone', { count: res.remaining }) : t('conflictAllDone')]
              if (res.mode !== 'remote' && res.push && res.push.merged) parts.push(t('conflictMergedByServer'))
              if (res.push && res.push.conflict) parts.push(t('conflictCopiedAgain'))
              setMsg({ kind: res.push && res.push.conflict ? 'err' : 'ok', text: parts.join(' · ') })
              setEditing('')
              if (res.sync && props.onResolved) props.onResolved(res.sync)
              return load()
            })
            .catch(function (e) {
              setMsg({ kind: 'err', text: errorText(e) })
              return load()
            })
            .then(function () {
              if (alive.current) setBusy('')
            })
        }

        var items = (data && data.conflicts) || []

        return h(
          'div',
          { className: 'ph-conflict-wrap' },
          h(
            'div',
            { className: 'ph-set-top' },
            h('div', { className: 'ph-set-title' }, t('conflictTitle')),
            h('button', { type: 'button', className: 'ph-btn sm', onClick: props.onBack }, t('back')),
          ),
          msg ? h('div', { className: 'ph-alert ' + msg.kind }, msg.text) : null,
          !loaded
            ? h('div', { className: 'ph-empty-card' }, h('div', { className: 'ph-muted' }, t('loading')))
            : items.length === 0
              ? h('div', { className: 'ph-empty-card' }, h('div', { className: 'ph-muted' }, t('conflictEmpty')))
              : items.map(function (item) {
                  var isEd = editing === item.copy
                  var canMerge =
                    item.main &&
                    item.local &&
                    !item.main.binary &&
                    !item.local.binary &&
                    !item.main.oversized &&
                    !item.local.oversized
                  var isBusy = busy === item.copy
                  return h(
                    'div',
                    { key: item.copy, className: 'ph-card' },
                    h(
                      'div',
                      { className: 'ph-card-head' },
                      h('div', { className: 'ph-card-title' }, item.path),
                      h('span', { className: 'ph-muted' }, item.copy),
                    ),
                    item.diff && item.diff.newlineOnly
                      ? h('div', { className: 'ph-muted', style: { padding: '0 21px 6px' } },
                          '两边正文仅换行符不同（CRLF / LF），内容一致。')
                      : null,
                    h(
                      'div',
                      { className: 'ph-conflict-cols' },
                      h(
                        'div',
                        { className: 'ph-conflict-pane' },
                        h('div', { className: 'ph-conflict-pane-head' }, t('conflictRemote')),
                        renderConflictSide(item.main, item.diff && item.diff.mainLines),
                      ),
                      h(
                        'div',
                        { className: 'ph-conflict-pane' },
                        h('div', { className: 'ph-conflict-pane-head' }, t('conflictLocal')),
                        renderConflictSide(item.local, item.diff && item.diff.localLines),
                      ),
                    ),
                    isEd
                      ? h(
                          'div',
                          { style: { padding: '0 21px 18px' } },
                          h('textarea', {
                            className: 'ph-textarea',
                            style: { minHeight: '240px', fontFamily: 'Consolas,monospace' },
                            value: draft,
                            onChange: function (e) {
                              setDraft(e.target.value)
                            },
                          }),
                        )
                      : null,
                    h(
                      'div',
                      { className: 'ph-conflict-foot' },
                      isEd
                        ? h(
                            React.Fragment,
                            null,
                            h(
                              'button',
                              {
                                type: 'button',
                                className: 'ph-btn sm',
                                onClick: function () {
                                  setEditing('')
                                },
                              },
                              t('cancel'),
                            ),
                            h(
                              'button',
                              {
                                type: 'button',
                                className: 'ph-btn sm primary',
                                disabled: isBusy,
                                onClick: function () {
                                  askOrResolve(item, 'merged', draft)
                                },
                              },
                              confirmKey === item.copy + ':merged' ? t('conflictConfirmMerged') : t('conflictSaveMerged'),
                            ),
                          )
                        : h(
                            React.Fragment,
                            null,
                            h(
                              'button',
                              {
                                type: 'button',
                                className: 'ph-btn sm',
                                disabled: isBusy,
                                onClick: function () {
                                  askOrResolve(item, 'remote')
                                },
                              },
                              confirmKey === item.copy + ':remote' ? t('conflictConfirmRemote') : t('conflictKeepRemote'),
                            ),
                            h(
                              'button',
                              {
                                type: 'button',
                                className: 'ph-btn sm danger',
                                disabled: isBusy,
                                onClick: function () {
                                  askOrResolve(item, 'local')
                                },
                              },
                              confirmKey === item.copy + ':local' ? t('conflictConfirmLocal') : t('conflictUseLocal'),
                            ),
                            canMerge
                              ? h(
                                  'button',
                                  {
                                    type: 'button',
                                    className: 'ph-btn sm primary',
                                    disabled: isBusy,
                                    onClick: function () {
                                      setEditing(item.copy)
                                      setDraft((item.main && item.main.text) || '')
                                    },
                                  },
                                  t('conflictManual'),
                                )
                              : null,
                          ),
                    ),
                  )
                }),
        )
      }

      // ------------------------------------------------------------ 极简设置视图（统一单步保存 + 折叠高级选项）

      function SettingsView(props) {
        // CalDAV 状态
        var sCalStatus = React.useState(null)
        var calStatus = sCalStatus[0]
        var setCalStatus = sCalStatus[1]
        var sCalUrl = React.useState('')
        var calUrl = sCalUrl[0]
        var setCalUrl = sCalUrl[1]
        var sCalUser = React.useState('')
        var calUser = sCalUser[0]
        var setCalUser = sCalUser[1]
        var sCalPwd = React.useState('')
        var calPwd = sCalPwd[0]
        var setCalPwd = sCalPwd[1]
        var sCalBusy = React.useState(false)
        var calBusy = sCalBusy[0]
        var setCalBusy = sCalBusy[1]
        var sCalMsg = React.useState(null)
        var calMsg = sCalMsg[0]
        var setCalMsg = sCalMsg[1]
        var calClearConfirm = useTimedConfirm(3500)

        // 存储状态（WebDAV / Obsidian）
        var sStore = React.useState(null)
        var store = sStore[0]
        var setStore = sStore[1]
        var sBackend = React.useState('webdav')
        var backend = sBackend[0]
        var setBackend = sBackend[1]
        var sWdUrl = React.useState('')
        var wdUrl = sWdUrl[0]
        var setWdUrl = sWdUrl[1]
        var sWdUser = React.useState('')
        var wdUser = sWdUser[0]
        var setWdUser = sWdUser[1]
        var sWdPwd = React.useState('')
        var wdPwd = sWdPwd[0]
        var setWdPwd = sWdPwd[1]
        // 密码框是否已被用户改写；未改写且已存密码时显示掩码圆点
        var sCalPwdTyping = React.useState(false)
        var calPwdTyping = sCalPwdTyping[0]
        var setCalPwdTyping = sCalPwdTyping[1]
        var sWdPwdTyping = React.useState(false)
        var wdPwdTyping = sWdPwdTyping[0]
        var setWdPwdTyping = sWdPwdTyping[1]
        var sWdDir = React.useState('daily')
        var wdDir = sWdDir[0]
        var setWdDir = sWdDir[1]
        var sWdTls = React.useState(true)
        var wdTls = sWdTls[0]
        var setWdTls = sWdTls[1]
        var sVault = React.useState('')
        var vaultPath = sVault[0]
        var setVaultPath = sVault[1]
        var sTodoFile = React.useState('收件箱.md')
        var todoFile = sTodoFile[0]
        var setTodoFile = sTodoFile[1]
        var sFavDir = React.useState('收藏')
        var favDir = sFavDir[0]
        var setFavDir = sFavDir[1]
        var sDebounce = React.useState(30000)
        var debounceMs = sDebounce[0]
        var setDebounceMs = sDebounce[1]
        var sAdvOpen = React.useState(false)
        var advOpen = sAdvOpen[0]
        var setAdvOpen = sAdvOpen[1]
        var sStoreBusy = React.useState(false)
        var storeBusy = sStoreBusy[0]
        var setStoreBusy = sStoreBusy[1]
        var sStoreMsg = React.useState(null)
        var storeMsg = sStoreMsg[0]
        var setStoreMsg = sStoreMsg[1]
        var wdClearConfirm = useTimedConfirm(3500)

        var alive = React.useRef(true)
        React.useEffect(function () {
          alive.current = true
          return function () {
            alive.current = false
          }
        }, [])

        function applyCal(d) {
          if (!alive.current || !d) return
          setCalStatus(d)
          setCalUrl(d.serverUrl || '')
          setCalUser(d.username || '')
        }

        function applyStore(d, keepDraft) {
          if (!alive.current || !d) return
          setStore(d)
          if (props.onStoreChanged) props.onStoreChanged(d)
          if (keepDraft) return
          setBackend(d.backend === 'obsidian' ? 'obsidian' : 'webdav')
          setVaultPath(d.vaultPath || (d.vaults && d.vaults[0] ? d.vaults[0].path : ''))
          setTodoFile(d.todoFile || '收件箱.md')
          setFavDir(d.favoritesDir || '收藏')
          setDebounceMs(Number(d.pushDebounceMs) || 30000)
          var wd = d.webdav || {}
          setWdUrl(wd.serverUrl || '')
          setWdUser(wd.username || '')
          setWdDir(wd.remoteDir || 'daily')
          setWdTls(wd.rejectUnauthorized !== false)
        }

        React.useEffect(function () {
          api('calendar', 'status')
            .then(applyCal)
            .catch(function () {})
          api('obsidian', 'status')
            .then(function (d) {
              applyStore(d, false)
            })
            .catch(function () {})
        }, [])

        // CalDAV 一步保存并连接
        function saveCaldav() {
          if (calBusy) return
          var url = calUrl.trim()
          var user = calUser.trim()
          if ((url || user) && (!url || !user)) {
            setCalMsg({ kind: 'err', text: t('needUrlAndUser') })
            return
          }
          setCalBusy(true)
          setCalMsg(null)
          var payload = { serverUrl: url, username: user }
          if (calPwd.trim() && calPwd !== PWD_MASK) payload.password = calPwd
          api('calendar', 'save-connection', payload)
            .then(function (res) {
              if (!alive.current) return
              if (res.needPassword) {
                setCalStatus(res)
                setCalMsg({ kind: 'warn', text: t('needPassword') })
                return
              }
              setCalPwd('')
              setCalPwdTyping(false)
              setCalStatus(res)
              setCalMsg({ kind: 'ok', text: url ? t('savedOk') : t('savedLocalOk') })
              if (props.onCalendarChanged) props.onCalendarChanged()
            })
            .catch(function (e) {
              if (alive.current) setCalMsg({ kind: 'err', text: errorText(e) })
            })
            .then(function () {
              if (alive.current) setCalBusy(false)
            })
        }

        function clearCalPwd() {
          if (calBusy) return
          if (!calClearConfirm[0]) {
            calClearConfirm[1]()
            return
          }
          calClearConfirm[2]()
          setCalBusy(true)
          setCalMsg(null)
          api('calendar', 'clear-password')
            .then(function () {
              return api('calendar', 'status')
            })
            .then(function (st) {
              applyCal(st)
              setCalPwd('')
              setCalPwdTyping(false)
              setCalMsg({ kind: 'ok', text: t('pwdCleared') })
              if (props.onCalendarChanged) props.onCalendarChanged()
            })
            .catch(function (e) {
              if (alive.current) setCalMsg({ kind: 'err', text: errorText(e) })
            })
            .then(function () {
              if (alive.current) setCalBusy(false)
            })
        }

        // 存储一步保存并连接（调用新 save-connection 接口）
        function saveStorage() {
          if (storeBusy) return
          if (backend === 'webdav') {
            var u = wdUrl.trim()
            var n = wdUser.trim()
            if ((u || n) && (!u || !n)) {
              setStoreMsg({ kind: 'err', text: t('needUrlAndUser') })
              return
            }
          }
          setStoreBusy(true)
          setStoreMsg(null)
          var body = {
            backend: backend,
            vaultPath: vaultPath,
            todoFile: todoFile.trim() || '收件箱.md',
            favoritesDir: favDir.trim() || '收藏',
            webdavServerUrl: wdUrl.trim(),
            webdavUsername: wdUser.trim(),
            webdavRemoteDir: wdDir.trim() || 'daily',
            webdavRejectUnauthorized: wdTls,
            pushDebounceMs: Number(debounceMs) || 30000,
          }
          if (backend === 'webdav' && wdPwd.trim() && wdPwd !== PWD_MASK) body.password = wdPwd

          api('obsidian', 'save-connection', body)
            .then(function (res) {
              if (!alive.current) return
              setWdPwd('')
              setWdPwdTyping(false)
              applyStore(res, false)
              setStoreMsg({ kind: 'ok', text: res.verified ? t('savedOk') : t('savedLocalOk') })
            })
            .catch(function (e) {
              if (alive.current) setStoreMsg({ kind: 'err', text: errorText(e) })
            })
            .then(function () {
              if (alive.current) setStoreBusy(false)
            })
        }

        function testWebdav() {
          if (storeBusy) return
          setStoreBusy(true)
          setStoreMsg(null)
          api('obsidian', 'test', {
            webdavServerUrl: wdUrl.trim(),
            webdavUsername: wdUser.trim(),
            webdavRejectUnauthorized: wdTls,
            password: wdPwd.trim() && wdPwd !== PWD_MASK ? wdPwd : undefined,
          })
            .then(function () {
              if (alive.current) setStoreMsg({ kind: 'ok', text: t('testOk') })
            })
            .catch(function (e) {
              if (alive.current) setStoreMsg({ kind: 'err', text: errorText(e) })
            })
            .then(function () {
              if (alive.current) setStoreBusy(false)
            })
        }

        function clearWebdavPwd() {
          if (storeBusy) return
          if (!wdClearConfirm[0]) {
            wdClearConfirm[1]()
            return
          }
          wdClearConfirm[2]()
          setStoreBusy(true)
          setStoreMsg(null)
          api('obsidian', 'clear-password')
            .then(function (res) {
              applyStore(res, true)
              setWdPwd('')
              setWdPwdTyping(false)
              setStoreMsg({ kind: 'ok', text: t('pwdCleared') })
            })
            .catch(function (e) {
              if (alive.current) setStoreMsg({ kind: 'err', text: errorText(e) })
            })
            .then(function () {
              if (alive.current) setStoreBusy(false)
            })
        }

        function syncNow() {
          if (storeBusy) return
          setStoreBusy(true)
          setStoreMsg(null)
          api('obsidian', 'sync')
            .then(function (res) {
              if (!alive.current) return
              if (res.status) applyStore(res.status, true)
              setStoreMsg({ kind: 'ok', text: t('syncOk') })
            })
            .catch(function (e) {
              if (alive.current) setStoreMsg({ kind: 'err', text: errorText(e) })
            })
            .then(function () {
              if (alive.current) setStoreBusy(false)
            })
        }

        function rescanVaults() {
          if (storeBusy) return
          setStoreBusy(true)
          api('obsidian', 'vaults')
            .then(function (res) {
              // 保留草稿字段，只更新 vaults 列表与状态
              applyStore(res, true)
              if (!vaultPath && res.vaults && res.vaults[0]) setVaultPath(res.vaults[0].path)
            })
            .catch(function (e) {
              if (alive.current) setStoreMsg({ kind: 'err', text: errorText(e) })
            })
            .then(function () {
              if (alive.current) setStoreBusy(false)
            })
        }

        var calOk = Boolean(calStatus && calStatus.configured && calStatus.hasPassword)
        var calBadgeCls = calOk ? 'ph-pill ok' : calStatus && calStatus.configured ? 'ph-pill warn' : 'ph-pill'
        var calBadgeTxt = calOk ? t('configured') : calStatus && calStatus.configured ? t('needPassword') : t('notConfigured')

        // 设置页的「已连接」与同步按钮只跟云同步是否配齐有关，不看本地可读性。
        var storeOk = Boolean(store && (store.syncReady !== undefined ? store.syncReady : store.configured))
        var wdHasPwd = Boolean(store && store.webdav && store.webdav.hasPassword)
        // 已保存密码且用户尚未改写 → 用掩码圆点代替空白
        var calPwdMasked = Boolean(calStatus && calStatus.hasPassword) && !calPwdTyping && !calPwd
        var wdPwdMasked = wdHasPwd && !wdPwdTyping && !wdPwd
        var sync = (store && store.sync) || {}
        var conflicts = Number(sync.conflictCount) || 0
        var debounceOpts = (store && store.pushDebounceOptions) || [1000, 5000, 10000, 30000, 60000]
        var vaults = (store && store.vaults) || []

        return h(
          'div',
          { className: 'ph-set-wrap' },
          h(
            'div',
            { className: 'ph-set-top' },
            h('div', { className: 'ph-set-title' }, t('settingsTitle')),
            h('button', { type: 'button', className: 'ph-btn sm', onClick: props.onDone }, t('back')),
          ),

          // 卡片 1：日历与联系人
          h(
            'div',
            { className: 'ph-set-card' },
            h(
              'div',
              { className: 'ph-set-card-head' },
              h(
                'div',
                null,
                h('div', { className: 'ph-set-card-title' }, t('secCaldav')),
                h('div', { className: 'ph-set-card-sub' }, t('secCaldavSub')),
              ),
              h('span', { className: calBadgeCls }, h('span', { className: 'ph-dot' }), calBadgeTxt),
            ),
            h(
              'div',
              { className: 'ph-set-body' },
              calMsg ? h('div', { className: 'ph-alert ' + calMsg.kind, style: { marginBottom: 0 } }, calMsg.text) : null,
              h(
                'div',
                { className: 'ph-form-grid' },
                h('label', { className: 'ph-form-label' }, t('serverUrl')),
                h('input', {
                  className: 'ph-input',
                  placeholder: 'https://cloud.example.com/remote.php/dav',
                  value: calUrl,
                  onChange: function (e) {
                    setCalUrl(e.target.value)
                  },
                }),
                h('label', { className: 'ph-form-label' }, t('username')),
                h('input', {
                  className: 'ph-input',
                  value: calUser,
                  onChange: function (e) {
                    setCalUser(e.target.value)
                  },
                }),
                h('label', { className: 'ph-form-label' }, t('password')),
                h('input', {
                  type: 'password',
                  className: 'ph-input',
                  autoComplete: 'new-password',
                  placeholder: calStatus && calStatus.hasPassword ? t('passwordSavedPlaceholder') : t('passwordPlaceholder'),
                  value: calPwdMasked ? PWD_MASK : calPwd,
                  onFocus: function (e) {
                    if (!calPwdMasked) return
                    var el = e.target
                    // 等 mouseup 之后再全选，否则点击会撤销选区
                    setTimeout(function () {
                      try {
                        el.select()
                      } catch (_) {}
                    }, 0)
                  },
                  onChange: function (e) {
                    var raw = e.target.value || ''
                    if (raw === PWD_MASK) return
                    setCalPwdTyping(true)
                    setCalPwd(stripPwdMask(raw))
                  },
                  onBlur: function () {
                    if (!calPwd) setCalPwdTyping(false)
                  },
                }),
              ),
            ),
            h(
              'div',
              { className: 'ph-set-foot' },
              calStatus && calStatus.hasPassword
                ? h(
                    'button',
                    { type: 'button', className: 'ph-btn sm ghost', disabled: calBusy, onClick: clearCalPwd },
                    calClearConfirm[0] ? t('confirmClearPwd') : t('clearPwd'),
                  )
                : h('span', null),
              h(
                'div',
                { className: 'ph-set-actions' },
                h(
                  'button',
                  { type: 'button', className: 'ph-btn sm primary', disabled: calBusy, onClick: saveCaldav },
                  calBusy ? t('saving') : t('saveConnect'),
                ),
              ),
            ),
          ),

          // 卡片 2：待办与收藏存储
          h(
            'div',
            { className: 'ph-set-card' },
            h(
              'div',
              { className: 'ph-set-card-head' },
              h(
                'div',
                null,
                h('div', { className: 'ph-set-card-title' }, t('secStorage')),
                h('div', { className: 'ph-set-card-sub' }, t('secStorageSub')),
              ),
              h(
                'div',
                { className: 'ph-seg' },
                h(
                  'button',
                  {
                    type: 'button',
                    className: 'ph-seg-btn' + (backend === 'webdav' ? ' active' : ''),
                    onClick: function () {
                      setBackend('webdav')
                    },
                  },
                  t('backendWebdav'),
                ),
                h(
                  'button',
                  {
                    type: 'button',
                    className: 'ph-seg-btn' + (backend === 'obsidian' ? ' active' : ''),
                    onClick: function () {
                      setBackend('obsidian')
                    },
                  },
                  t('backendObsidian'),
                ),
              ),
            ),
            h(
              'div',
              { className: 'ph-set-body' },
              storeMsg ? h('div', { className: 'ph-alert ' + storeMsg.kind, style: { marginBottom: 0 } }, storeMsg.text) : null,
              backend === 'webdav' && store && !storeOk && store.hint
                ? h('div', { className: 'ph-alert warn', style: { marginBottom: 0 } }, store.hint)
                : null,
              conflicts > 0
                ? h(
                    'div',
                    { className: 'ph-alert warn', style: { marginBottom: 0 } },
                    h('span', null, t('conflictBadge', { count: conflicts })),
                    h(
                      'button',
                      { type: 'button', className: 'ph-btn sm', onClick: props.onOpenConflicts },
                      t('viewConflicts', { count: conflicts }),
                    ),
                  )
                : null,

              backend === 'webdav'
                ? h(
                    'div',
                    { className: 'ph-form-grid' },
                    h('label', { className: 'ph-form-label' }, t('serverUrl')),
                    h('input', {
                      className: 'ph-input',
                      placeholder: 'https://cloud.example.com/remote.php/dav/files/user',
                      value: wdUrl,
                      onChange: function (e) {
                        setWdUrl(e.target.value)
                      },
                    }),
                    h('label', { className: 'ph-form-label' }, t('username')),
                    h('input', {
                      className: 'ph-input',
                      value: wdUser,
                      onChange: function (e) {
                        setWdUser(e.target.value)
                      },
                    }),
                    h('label', { className: 'ph-form-label' }, t('password')),
                    h('input', {
                      type: 'password',
                      className: 'ph-input',
                      autoComplete: 'new-password',
                      placeholder: wdHasPwd ? t('passwordSavedPlaceholder') : t('passwordPlaceholder'),
                      value: wdPwdMasked ? PWD_MASK : wdPwd,
                      onFocus: function (e) {
                        if (!wdPwdMasked) return
                        var el = e.target
                        setTimeout(function () {
                          try {
                            el.select()
                          } catch (_) {}
                        }, 0)
                      },
                      onChange: function (e) {
                        var raw = e.target.value || ''
                        if (raw === PWD_MASK) return
                        setWdPwdTyping(true)
                        setWdPwd(stripPwdMask(raw))
                      },
                      onBlur: function () {
                        if (!wdPwd) setWdPwdTyping(false)
                      },
                    }),
                  )
                : h(
                    'div',
                    { className: 'ph-form-grid' },
                    h('label', { className: 'ph-form-label' }, t('vaultSelect')),
                    h(
                      'div',
                      { className: 'ph-form-row' },
                      vaults.length > 0
                        ? h(
                            'select',
                            {
                              className: 'ph-select',
                              value: vaultPath,
                              onChange: function (e) {
                                setVaultPath(e.target.value)
                              },
                            },
                            vaults.map(function (v) {
                              return h('option', { key: v.path, value: v.path }, (v.name || v.path) + ' — ' + v.path)
                            }),
                          )
                        : h('input', {
                            className: 'ph-input',
                            placeholder: t('vaultNone'),
                            value: vaultPath,
                            onChange: function (e) {
                              setVaultPath(e.target.value)
                            },
                          }),
                      h('button', { type: 'button', className: 'ph-btn sm', disabled: storeBusy, onClick: rescanVaults }, t('vaultRescan')),
                    ),
                  ),

              // 折叠高级选项
              h(
                'button',
                {
                  type: 'button',
                  className: 'ph-disclosure-btn',
                  onClick: function () {
                    setAdvOpen(!advOpen)
                  },
                },
                h(IconChevron, { dir: advOpen ? 'down' : 'right' }),
                t('advanced'),
              ),
              advOpen
                ? h(
                    'div',
                    { className: 'ph-advanced-box' },
                    h(
                      'div',
                      { className: 'ph-form-grid' },
                      backend === 'webdav' ? h('label', { className: 'ph-form-label' }, t('remoteDir')) : null,
                      backend === 'webdav'
                        ? h('input', {
                            className: 'ph-input',
                            value: wdDir,
                            onChange: function (e) {
                              setWdDir(e.target.value)
                            },
                          })
                        : null,
                      h('label', { className: 'ph-form-label' }, t('todoFile')),
                      h('input', {
                        className: 'ph-input',
                        value: todoFile,
                        onChange: function (e) {
                          setTodoFile(e.target.value)
                        },
                      }),
                      h('label', { className: 'ph-form-label' }, t('favDir')),
                      h('input', {
                        className: 'ph-input',
                        value: favDir,
                        onChange: function (e) {
                          setFavDir(e.target.value)
                        },
                      }),
                      backend === 'webdav' ? h('label', { className: 'ph-form-label' }, t('pushDebounce')) : null,
                      backend === 'webdav'
                        ? h(
                            'select',
                            {
                              className: 'ph-select',
                              value: String(debounceMs),
                              onChange: function (e) {
                                setDebounceMs(Number(e.target.value))
                              },
                            },
                            debounceOpts.map(function (ms) {
                              return h('option', { key: ms, value: String(ms) }, t('debounceSec', { n: Math.round(ms / 1000) }))
                            }),
                          )
                        : null,
                    ),
                    backend === 'webdav'
                      ? h(
                          'label',
                          { className: 'ph-check-label' },
                          h('input', {
                            type: 'checkbox',
                            checked: !wdTls,
                            onChange: function (e) {
                              setWdTls(!e.target.checked)
                            },
                          }),
                          h('span', null, t('ignoreTls')),
                        )
                      : null,
                  )
                : null,
            ),
            h(
              'div',
              { className: 'ph-set-foot' },
              h(
                'div',
                { style: { display: 'flex', alignItems: 'center', gap: '12px', flexWrap: 'wrap' } },
                backend === 'webdav' && wdHasPwd
                  ? h(
                      'button',
                      { type: 'button', className: 'ph-btn sm ghost', disabled: storeBusy, onClick: clearWebdavPwd },
                      wdClearConfirm[0] ? t('confirmClearPwd') : t('clearPwd'),
                    )
                  : null,
                backend === 'webdav' && storeOk
                  ? h(
                      'span',
                      { className: 'ph-muted' },
                      sync.lastSyncAt ? t('lastSync', { time: formatShortStamp(sync.lastSyncAt) }) : t('neverSync'),
                      store && store.pendingPushes > 0 ? ' · ' + t('pendingPush', { count: store.pendingPushes }) : '',
                    )
                  : null,
              ),
              h(
                'div',
                { className: 'ph-set-actions' },
                backend === 'webdav' && storeOk
                  ? h('button', { type: 'button', className: 'ph-btn sm', disabled: storeBusy, onClick: syncNow }, t('syncNow'))
                  : null,
                backend === 'webdav'
                  ? h('button', { type: 'button', className: 'ph-btn sm', disabled: storeBusy, onClick: testWebdav }, t('testConn'))
                  : null,
                h(
                  'button',
                  { type: 'button', className: 'ph-btn sm primary', disabled: storeBusy, onClick: saveStorage },
                  storeBusy ? t('saving') : backend === 'webdav' ? t('saveConnect') : t('saveSettings'),
                ),
              ),
            ),
          ),
        )
      }

      // ------------------------------------------------------------ 主面板外壳

      function Panel() {
        var sTab = React.useState(viewCache.tab || 'calendar')
        var tab = sTab[0]
        var setTab = sTab[1]
        var sPrev = React.useState('calendar')
        var prevTab = sPrev[0]
        var setPrevTab = sPrev[1]
        var sStore = React.useState(viewCache.obsidian)
        var store = sStore[0]
        var setStore = sStore[1]
        var sRefresh = React.useState(0)
        var refreshKey = sRefresh[0]
        var setRefreshKey = sRefresh[1]
        var sManual = React.useState(false)
        var manualRefresh = sManual[0]
        var setManualRefresh = sManual[1]
        var sBusy = React.useState(false)
        var busy = sBusy[0]
        var setBusy = sBusy[1]

        var sigRef = React.useRef('')
        var lastAutoRef = React.useRef(Date.now())

        function loadStoreStatus() {
          return api('obsidian', 'status')
            .then(function (d) {
              viewCache.obsidian = d
              setStore(function (prev) {
                return sameOrPrev(prev, d)
              })
            })
            .catch(function () {})
        }

        React.useEffect(function () {
          loadStoreStatus()
        }, [])

        // 待办/收藏能不能读：看本地数据可用（readable），而不是云同步是否配齐。
        // 没配云同步也照样读写本地缓存，所以面板不该把它当成「未配置」直接空着。
        var readable = Boolean(store && (store.readable !== undefined ? store.readable : store.configured))
        var syncReady = Boolean(store && (store.syncReady !== undefined ? store.syncReady : store.configured))

        // 仅在待办/收藏页且本地数据可读时执行 3 秒轻量签名轮询，绝不打扰日历/联系人/冲突/设置页
        React.useEffect(
          function () {
            if ((tab !== 'todo' && tab !== 'favorite') || !readable) return
            var active = true
            var timer = setInterval(function () {
              if (!active || (typeof document !== 'undefined' && document.hidden)) return
              api('obsidian', 'signature')
                .then(function (sig) {
                  if (!active) return
                  var str = JSON.stringify(sig)
                  if (sigRef.current && sigRef.current !== str) {
                    sigRef.current = str
                    setManualRefresh(false)
                    setRefreshKey(function (k) {
                      return k + 1
                    })
                    loadStoreStatus()
                  } else {
                    sigRef.current = str
                  }
                })
                .catch(function () {})
            }, SIGNATURE_POLL_MS)
            return function () {
              active = false
              clearInterval(timer)
            }
          },
          [tab, readable],
        )

        // 10 分钟定时后台刷新
        React.useEffect(
          function () {
            if (tab === 'settings' || tab === 'conflict') return
            var timer = setInterval(function () {
              lastAutoRef.current = Date.now()
              setManualRefresh(false)
              setRefreshKey(function (k) {
                return k + 1
              })
            }, AUTO_REFRESH_MS)
            return function () {
              clearInterval(timer)
            }
          },
          [tab],
        )

        function changeTab(next) {
          if (tab !== 'settings' && tab !== 'conflict') setPrevTab(tab)
          if (next !== 'settings' && next !== 'conflict') viewCache.tab = next
          setTab(next)
        }

        function triggerRefresh() {
          if (busy) return
          setManualRefresh(true)
          setRefreshKey(function (k) {
            return k + 1
          })
          loadStoreStatus()
        }

        var configured = readable
        var sync = (store && store.sync) || {}
        var conflictCount = Number(sync.conflictCount) || 0

        var statusBadge = null
        if (conflictCount > 0) {
          statusBadge = h(
            'button',
            {
              type: 'button',
              className: 'ph-pill warn clickable',
              onClick: function () {
                changeTab('conflict')
              },
            },
            h('span', { className: 'ph-dot' }),
            t('conflictBadge', { count: conflictCount }),
          )
        } else if (readable) {
          var isCloud = store.backend !== 'obsidian'
          var cls = 'ph-pill clickable'
          var txt
          if (isCloud && !syncReady) {
            // 云同步没配齐：数据只在本地缓存，不推云端；点进设置去配。
            cls += ' warn'
            txt = t('localOnlyBadge')
          } else if (sync.offline) {
            cls += ' warn'
            txt = t('offlineBadge')
          } else if (sync.lastError) {
            cls += ' err'
            txt = t('syncErrBadge')
          } else if (isCloud) {
            cls += ' ok'
            txt = t('cloudBadge', { dir: (store.webdav && store.webdav.remoteDir) || 'daily' })
          } else {
            cls += ' ok'
            txt = t('localBadge', { name: store.vaultName || 'Vault' })
          }
          statusBadge = h(
            'button',
            {
              type: 'button',
              className: cls,
              onClick: function () {
                changeTab('settings')
              },
            },
            h('span', { className: 'ph-dot' }),
            txt,
          )
        }

        var fillBody = tab === 'calendar' || tab === 'favorite'
        var content = null
        if (tab === 'calendar') {
          content = h(CalendarView, {
            refreshKey: refreshKey,
            manualRefresh: manualRefresh,
            onBusy: setBusy,
            onOpenSettings: function () {
              changeTab('settings')
            },
          })
        } else if (tab === 'todo') {
          content = h(TodoView, {
            configured: configured,
            refreshKey: refreshKey,
            onBusy: setBusy,
            onOpenSettings: function () {
              changeTab('settings')
            },
          })
        } else if (tab === 'favorite') {
          content = h(FavoritesView, {
            configured: configured,
            refreshKey: refreshKey,
            onBusy: setBusy,
            onOpenSettings: function () {
              changeTab('settings')
            },
          })
        } else if (tab === 'contact') {
          content = h(ContactsView, {
            refreshKey: refreshKey,
            onBusy: setBusy,
            onOpenSettings: function () {
              changeTab('settings')
            },
          })
        } else if (tab === 'conflict') {
          content = h(ConflictView, {
            refreshKey: refreshKey,
            onBack: function () {
              changeTab(prevTab || 'todo')
            },
            onResolved: function () {
              loadStoreStatus()
            },
          })
        } else {
          content = h(SettingsView, {
            onDone: function () {
              changeTab(prevTab || 'calendar')
            },
            onOpenConflicts: function () {
              changeTab('conflict')
            },
            onCalendarChanged: function () {
              viewCache.calendar = null
              viewCache.contacts = null
              setManualRefresh(true)
              setRefreshKey(function (k) {
                return k + 1
              })
            },
            onStoreChanged: function (nextStore) {
              viewCache.obsidian = nextStore
              setStore(nextStore)
            },
          })
        }

        return h(
          'div',
          { className: 'ph-root' },
          h(
            'div',
            { className: 'ph-head' },
            h(
              'div',
              { className: 'ph-head-left' },
              h('span', { className: 'ph-brand-mark' }, h(PanelIcon, { size: 24 })),
              h('span', { className: 'ph-title' }, t('panelTitle')),
              statusBadge,
            ),
            h(
              'div',
              { className: 'ph-head-right' },
              h(
                'div',
                { className: 'ph-seg', role: 'tablist' },
                ['calendar', 'todo', 'favorite', 'contact'].map(function (id) {
                  var labelKey =
                    id === 'calendar'
                      ? 'tabCalendar'
                      : id === 'todo'
                        ? 'tabTodo'
                        : id === 'favorite'
                          ? 'tabFavorite'
                          : 'tabContact'
                  return h(
                    'button',
                    {
                      key: id,
                      type: 'button',
                      role: 'tab',
                      'aria-selected': tab === id ? 'true' : 'false',
                      className: 'ph-seg-btn' + (tab === id ? ' active' : ''),
                      onClick: function () {
                        changeTab(id)
                      },
                    },
                    t(labelKey),
                  )
                }),
              ),
              h(
                'button',
                {
                  type: 'button',
                  className: 'ph-iconbtn',
                  title: t('refresh'),
                  'aria-label': t('refresh'),
                  disabled: busy || tab === 'settings',
                  onClick: triggerRefresh,
                },
                h(IconRefresh, { spin: busy }),
              ),
              h(
                'button',
                {
                  type: 'button',
                  className: 'ph-iconbtn' + (tab === 'settings' ? ' active' : ''),
                  title: t('tabSettings'),
                  'aria-label': t('tabSettings'),
                  onClick: function () {
                    if (tab === 'settings') changeTab(prevTab || 'calendar')
                    else changeTab('settings')
                  },
                },
                h(IconSettings, null),
              ),
            ),
          ),
          h('div', { className: 'ph-body' + (fillBody ? ' fill' : '') }, content),
        )
      }

      // ------------------------------------------------------------ 插件入口

      return {
        name: 'dsh-select-tools-client',
        inject: ['slots', 'locale'],
        apply: function (ctx) {
          ensureStyle()

          try {
            var locale = ctx.locale
            if (locale && typeof locale.register === 'function') {
              ctx.effect(function () {
                try {
                  return locale.register(LOCALE_NS, {
                    zh: { panel: '日历 · 待办 · 收藏' },
                    en: { panel: 'Calendar · Todos · Favorites' },
                  })
                } catch (error) {
                  if (window.console) window.console.warn('[dsh-select-tools] locale register failed', error)
                  return undefined
                }
              }, 'dsh-select-tools: hub locale')
            }
          } catch (error) {
            if (window.console) window.console.warn('[dsh-select-tools] locale unavailable', error)
          }

          ctx.slots.inject('sidebar.panellist', function () {
            return ctx.slots.register(
              {
                name: 'sidebar.panellist',
                id: PANEL_ID,
                order: 30,
                label: function () {
                  return PANEL_LABELS[currentLang()] || PANEL_LABELS.zh
                },
                locale: LOCALE_NS,
              },
              PanelIcon,
            )
          })
          ctx.slots.inject('main', function () {
            return ctx.slots.register({ name: 'main', key: PANEL_ID }, Panel)
          })

          // 「刷新 DSH 界面」轮询
          var reloadTimer
          var reloadStopped = false
          var reloadInFlight = false
          function stopReloadPoll() {
            reloadStopped = true
            if (reloadTimer !== undefined) {
              clearInterval(reloadTimer)
              reloadTimer = undefined
            }
          }
          function pollReload() {
            if (reloadStopped || reloadInFlight) return
            reloadInFlight = true
            fetch(WATCH_PATH, {
              method: 'GET',
              cache: 'no-store',
              credentials: 'same-origin',
              headers: {
                accept: 'application/json',
                'x-dsh-reload-watch': '1',
              },
            })
              .then(function (response) {
                return response.ok ? response.json() : null
              })
              .then(function (state) {
                if (state && state.pending === true) {
                  stopReloadPoll()
                  window.location.reload()
                }
              })
              .catch(function () {})
              .then(function () {
                reloadInFlight = false
              })
          }
          if (typeof ctx.effect === 'function') {
            ctx.effect(function () {
              reloadTimer = setInterval(pollReload, POLL_MS)
              pollReload()
              return stopReloadPoll
            }, 'dsh-select-tools: reload watch')
          }
        },
      }
    },
  })
})()
