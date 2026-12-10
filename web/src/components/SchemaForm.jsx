import { useState } from "react";

export function SchemaForm({ schema, value, onChange }) {
  const properties = schema?.properties && typeof schema.properties === "object" ? schema.properties : {};
  const required = Array.isArray(schema?.required) ? schema.required : [];
  return (
    <div className="schema-form">
      {Object.entries(properties).map(([key, field]) => {
        const current = value?.[key];
        const title = field.title || humanize(key);
        const structured = field.type === "object" || field.type === "array" || current == null;
        return (
          <SchemaField
            key={key}
            name={key}
            title={title}
            schema={field}
            value={current}
            structured={structured}
            required={required.includes(key)}
            onValue={(next) => onChange({ ...value, [key]: next })}
          />
        );
      })}
    </div>
  );
}

function SchemaField({ name, title, schema, value, structured, required, onValue }) {
  const [jsonText, setJsonText] = useState(() => JSON.stringify(value ?? emptyFor(schema), null, 2));
  const [error, setError] = useState("");
  if (structured) {
    return (
      <label className={error ? "schema-field invalid" : "schema-field"}>
        <span>{title}</span>
        <textarea
          aria-label={title}
          spellCheck={false}
          rows={Math.min(16, Math.max(6, jsonText.split("\n").length + 1))}
          value={jsonText}
          onChange={(event) => {
            const nextText = event.target.value;
            setJsonText(nextText);
            try {
              const parsed = JSON.parse(nextText);
              setError("");
              onValue(parsed);
            } catch {
              setError("Enter valid JSON before saving.");
            }
          }}
        />
        {error ? <small role="alert">{error}</small> : null}
      </label>
    );
  }
  if (Array.isArray(schema.enum)) {
    return (
      <label className="schema-field">
        <span>{title}</span>
        <select value={value ?? ""} onChange={(event) => onValue(event.target.value)}>
          {schema.enum.map((option) => <option key={option} value={option}>{option}</option>)}
        </select>
      </label>
    );
  }
  return (
    <label className="schema-field">
      <span>{title}</span>
      <input
        name={name}
        type={schema.type === "number" || schema.type === "integer" ? "number" : "text"}
        min={schema.minimum}
        max={schema.maximum}
        step={schema.type === "integer" ? 1 : "any"}
        required={required}
        value={value ?? ""}
        onChange={(event) => {
          const raw = event.target.value;
          onValue(raw === "" ? "" : (schema.type === "number" || schema.type === "integer" ? Number(raw) : raw));
        }}
      />
    </label>
  );
}

function emptyFor(schema) {
  if (schema.type === "array") return [];
  if (schema.type === "object") return {};
  return "";
}

function humanize(value) {
  return value.replace(/_/g, " ").replace(/\b\w/g, (character) => character.toUpperCase());
}
