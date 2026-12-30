// One prompt with presets and user-authored answers. No task or storage dependencies.
class OrbitChoice extends HTMLElement {
  static stylesheet = new URL("orbit-choice.css", document.currentScript.src);
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
  }

  configure(question, draft = {}) {
    const { multiple, title, options, placeholder, limit } = question;
    this.question = question;
    this.custom = [...(draft.custom || [])];
    const root = this.shadowRoot;
    root.innerHTML = `
      <link rel="stylesheet" href="${OrbitChoice.stylesheet}">
      <fieldset>
        <legend><span></span><small>${multiple ? "多选" : "单选"}</small></legend>
        <div class="choices"></div>
        <div class="tags"></div>
        <div class="write">
          ${multiple ? "" : '<input aria-label="自定义选项" type="radio" name="option" value="custom">'}
          <input type="text" autocomplete="off" maxlength="${limit}">
          ${multiple ? '<button type="button" class="add">添加</button>' : ""}
        </div>
      </fieldset>`;
    root.querySelector("legend span").textContent = title;
    const box = root.querySelector(".choices");
    for (const [i, text] of options.entries()) {
      const label = document.createElement("label");
      const input = document.createElement("input");
      input.type = multiple ? "checkbox" : "radio";
      input.name = "option";
      input.value = i;
      input.checked = draft.checked?.includes(String(i)) || false;
      label.append(input, text);
      box.append(label);
    }
    this.textbox = root.querySelector("[type=text]");
    this.textbox.placeholder = placeholder;
    this.textbox.setAttribute("aria-label", placeholder);
    this.textbox.value = draft.typed || "";
    this.radio = root.querySelector("[value=custom]");
    if (this.radio)
      this.radio.checked = draft.checked?.includes("custom") || false;
    root.querySelector("fieldset").oninput = (e) => {
      if (e.target === this.textbox && this.radio) this.radio.checked = true;
      this.notify();
    };
    this.textbox.onkeydown = (e) => {
      if (e.key !== "Enter" || e.isComposing) return;
      e.preventDefault();
      if (multiple) this.addItem();
    };
    if (multiple) root.querySelector(".add").onclick = () => this.addItem();
    else this.radio.onclick = () => this.textbox.focus();
    this.renderTags();
  }

  get draft() {
    const checked = [...this.shadowRoot.querySelectorAll("input:checked")].map(
      (input) => input.value,
    );
    return { checked, typed: this.textbox.value, custom: [...this.custom] };
  }
  get answers() {
    const { checked, typed, custom } = this.draft;
    const choices = checked.map((i) =>
      i === "custom" ? typed.trim() : this.question.options[i],
    );
    // Include the unfinished last item even if the user submits without pressing “添加”.
    if (this.question.multiple) choices.push(...custom, typed.trim());
    return [...new Set(choices.filter(Boolean))];
  }
  notify() {
    this.dispatchEvent(new CustomEvent("choice-change", { bubbles: true }));
  }
  addItem() {
    const value = this.textbox.value.trim();
    if (!value) return this.textbox.focus();
    if (!this.custom.includes(value)) this.custom.push(value);
    this.textbox.value = "";
    this.renderTags();
    this.notify();
    this.textbox.focus();
  }
  renderTags() {
    const tags = this.shadowRoot.querySelector(".tags");
    tags.replaceChildren();
    this.custom.forEach((value, i) => {
      const item = document.createElement("button");
      item.type = "button";
      item.textContent = value + "  ×";
      item.setAttribute("aria-label", "移除 " + value);
      item.onclick = () => {
        this.custom.splice(i, 1);
        this.renderTags();
        this.notify();
        this.textbox.focus();
      };
      tags.append(item);
    });
  }
}
customElements.define("orbit-choice", OrbitChoice);
