// Node bundles this parser but exposes it only with --expose-internals.
const {parse} = require("internal/deps/acorn/acorn/dist/acorn");
const {readFileSync} = require("node:fs");

const functions = new Set(["FunctionDeclaration", "FunctionExpression", "ArrowFunctionExpression"]);
const decisions = new Set([
    "IfStatement", "ConditionalExpression", "LogicalExpression", "AssignmentPattern",
    "ForStatement", "ForInStatement", "ForOfStatement", "WhileStatement", "DoWhileStatement", "CatchClause",
]);
const logicalAssignments = new Set(["&&=", "||=", "??="]);

function measure(source) {
    let tree;
    const options = {ecmaVersion: "latest", locations: true, allowHashBang: true};
    try {
        tree = parse(source, {...options, sourceType: "commonjs", allowReturnOutsideFunction: true});
    } catch {
        tree = parse(source, {...options, sourceType: "module"});
    }

    const scores = [];
    const requires = [];
    function visit(node, parent, current) {
        if (node.type === "CallExpression" && node.callee.type === "Identifier" &&
            node.callee.name === "require" && node.arguments.length === 1) {
            const argument = node.arguments[0];
            if (argument.type === "Literal" && typeof argument.value === "string") {
                requires.push([node.loc.start.line, argument.value]);
            }
        }
        if (functions.has(node.type)) {
            const property = ["Property", "MethodDefinition", "PropertyDefinition"].includes(parent.type);
            const binding = parent.type === "VariableDeclarator" ? parent.id :
                property && (!parent.computed || parent.key.type === "Literal") ? parent.key : null;
            const inferredName = binding?.type === "Literal" ? String(binding.value) : binding?.name;
            const start = property && (parent.method || parent.type === "MethodDefinition") ? parent : node;
            current = {line: start.loc.start.line, name: node.id?.name ?? inferredName ?? "anonymous function", score: 1};
            scores.push(current);
        }
        if (current && (decisions.has(node.type) || node.optional === true ||
            (node.type === "AssignmentExpression" && logicalAssignments.has(node.operator)) ||
            (node.type === "SwitchCase" && node.test !== null))) current.score++;

        for (const value of Object.values(node)) {
            if (Array.isArray(value)) {
                for (const item of value) if (item?.type) visit(item, node, current);
            } else if (value?.type) {
                visit(value, node, current);
            }
        }
    }
    visit(tree);
    return {functions: scores, requires};
}

const sources = JSON.parse(readFileSync(0, "utf8"));
const results = sources.map(({file, source}) => {
    try {
        return {file, ...measure(source)};
    } catch (error) {
        return {file, error: error.message};
    }
});
process.stdout.write(JSON.stringify(results));
