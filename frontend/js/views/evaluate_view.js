window.SB_VIEWS = window.SB_VIEWS || {};
window.SB_VIEWS["evaluate-view"] = {
  template: `
  <div class="panel">
    <h2>在线求值</h2>
    <p class="lead">给定屏幕与时刻，计算应播内容（生效覆盖优先于正式发布；空屏覆盖即空播）。</p>
    <div class="row-form">
      <input v-model.number="screen_id" type="number" placeholder="屏幕ID" />
      <input v-model="now_hm" placeholder="HH:MM" />
      <input v-model="weekday" placeholder="星期1-7" />
      <button class="primary" @click="run">求值</button>
    </div>
    <div v-if="result" class="stat" style="margin-bottom:12px;">
      <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;">
        <span class="badge" :class="sourceClass">{{ sourceLabel }}</span>
        <span v-if="result.source === 'override'" class="badge warn">覆盖优先 · {{ effectLabel }}</span>
        <span v-if="result.play === null" class="badge bad">空播</span>
        <span v-else class="badge">有可播内容（{{ result.play.kind }}）</span>
      </div>
      <p class="hint" style="margin:8px 0 0;">求值时刻 {{ result.now_hm }}<template v-if="result.reason"> · {{ result.reason }}</template></p>
    </div>
    <pre style="white-space:pre-wrap;background:#0d1828;padding:12px;border-radius:10px;">{{ resultText }}</pre>
    <p class="err" v-if="error">{{ error }}</p>
  </div>`,
  data() {
    return {
      screen_id: 1, now_hm: "10:30", weekday: "1",
      result: null, resultText: "", error: ""
    };
  },
  computed: {
    sourceLabel() {
      const map = { override: "覆盖结果", publication: "正式发布", empty: "无内容" };
      return map[this.result?.source] || this.result?.source || "—";
    },
    sourceClass() {
      return this.result?.source === "override" ? "warn" : "";
    },
    effectLabel() {
      const map = { force_blank: "强制空屏", force_playlist: "强制清单", force_asset: "强制单素材" };
      return map[this.result?.effect] || this.result?.effect || "—";
    }
  },
  methods: {
    async run() {
      this.error = "";
      try {
        const r = await SB.api("/api/evaluate/screen", {
          method: "POST",
          body: JSON.stringify({ screen_id: this.screen_id, now_hm: this.now_hm, weekday: this.weekday })
        });
        this.result = r;
        this.resultText = JSON.stringify(r, null, 2);
      } catch (e) { this.error = e.message; }
    }
  }
};
