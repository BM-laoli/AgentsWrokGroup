// The host supplies the questions and receives drafts and final answers via DOM events.
class AgentQuestions extends HTMLElement {
  static stylesheet = new URL(
    "agent-questions.css",
    document.currentScript.src,
  );
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
  }
  configure(questions, drafts = []) {
    const root = this.shadowRoot;
    root.innerHTML = `<link rel="stylesheet" href="${AgentQuestions.stylesheet}">
      <div class="body"><slot></slot><section></section></div>
      <footer><small aria-live="polite"></small><button type="button" class="later">稍后回答</button>
      <button type="button" class="submit">提交回答</button></footer>`;
    const items = questions.map((question, i) => {
      const field = document.createElement("orbit-choice");
      field.configure(question, drafts[i]);
      root.querySelector("section").append(field);
      return field;
    });
    const emit = (name, detail) =>
      this.dispatchEvent(
        new CustomEvent(name, { detail, bubbles: true, composed: true }),
      );
    const submit = root.querySelector(".submit");
    const refresh = () => {
      const count = items.filter((item) => item.answers.length).length;
      root.querySelector("small").textContent =
        `已答 ${count} / ${items.length}`;
      submit.disabled = count !== items.length;
    };
    root.querySelector("section").addEventListener("choice-change", () => {
      refresh();
      emit(
        "answer-draft",
        items.map((item) => item.draft),
      );
    });
    root.querySelector(".later").onclick = () => emit("answer-later");
    submit.onclick = () => {
      if (submit.disabled) return;
      submit.disabled = true;
      emit(
        "answer-submit",
        items.map((item) => item.answers),
      );
    };
    refresh();
  }
}
customElements.define("agent-questions", AgentQuestions);
