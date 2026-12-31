import com.sun.source.tree.*;
import com.sun.source.util.JavacTask;
import com.sun.source.util.SourcePositions;
import com.sun.source.util.TreePathScanner;
import com.sun.source.util.TreeScanner;
import com.sun.source.util.Trees;
import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStreamReader;
import java.io.Writer;
import java.net.URI;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.util.Base64;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import javax.tools.*;

/** Parse in-memory fragments only. Never resolve dependencies or generate classes. */
public final class PrismJava {
    private static final String CLASS = "class Fragment {\n";
    private static final String METHOD = CLASS + "void fragment() {\n";
    private static final Set<String> LOG_METHODS = Set.of(
        "trace", "debug", "info", "warn", "warning", "error", "fatal", "severe", "fine", "log");

    public static void main(String[] args) throws IOException {
        JavaCompiler compiler = ToolProvider.getSystemJavaCompiler();
        BufferedReader input = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
        int index = 0;
        for (String line; (line = input.readLine()) != null; index++) {
            String result = null;
            try {
                byte[] bytes = Base64.getDecoder().decode(line);
                String code = StandardCharsets.UTF_8.newDecoder().decode(ByteBuffer.wrap(bytes)).toString();
                for (String prefix : List.of("", CLASS, METHOD)) {
                    result = parse(compiler, index, code, prefix);
                    if (result != null) break;
                }
            } catch (IOException | RuntimeException | StackOverflowError failure) {
                // Report an isolated parser failure without exposing source or diagnostics.
                result = index + "\tERROR";
            }
            System.out.println(result == null ? index + "\tSKIP" : result);
        }
    }

    private static String parse(JavaCompiler compiler, int index, String code, String prefix)
            throws IOException {
        int offset = prefix.isEmpty() ? 0 : prefix.equals(CLASS) ? 1 : 2;
        String source = prefix + code + "\n" + "}".repeat(offset);
        JavaFileObject file = new SimpleJavaFileObject(URI.create("mem:///Fragment.java"), JavaFileObject.Kind.SOURCE) {
            @Override public CharSequence getCharContent(boolean ignoreErrors) { return source; }
        };
        DiagnosticCollector<JavaFileObject> diagnostics = new DiagnosticCollector<>();
        try (StandardJavaFileManager files = compiler.getStandardFileManager(diagnostics, Locale.ROOT, StandardCharsets.UTF_8)) {
            JavacTask task = (JavacTask) compiler.getTask(Writer.nullWriter(), files, diagnostics,
                List.of("-proc:none"), null, List.of(file));
            CompilationUnitTree unit = task.parse().iterator().next();
            if (diagnostics.getDiagnostics().stream().anyMatch(d -> d.getKind() == Diagnostic.Kind.ERROR)) {
                return null;
            }
            SourcePositions positions = Trees.instance(task).getSourcePositions();
            // A partial fragment must not be able to close a wrapper and open another.
            if (offset > 0) {
                if (unit.getTypeDecls().size() != 1) return null;
                ClassTree wrapper = (ClassTree) unit.getTypeDecls().get(0);
                if (positions.getEndPosition(unit, wrapper) != source.length()) return null;
                if (offset == 2 && (wrapper.getMembers().size() != 1 ||
                    positions.getEndPosition(unit, wrapper.getMembers().get(0)) != source.length() - 1)) return null;
            }
            StringBuilder out = new StringBuilder().append(index).append("\tOK");
            final boolean shadowed = hasCustomInterruptionType(unit);
            new TreePathScanner<Void, Void>() {
                private void report(String rule, int start, int end) {
                    if (start < prefix.length() || end < start || end >= prefix.length() + code.length()) {
                        throw new IllegalArgumentException();
                    }
                    LineMap lines = unit.getLineMap();
                    long line = lines.getLineNumber(start);
                    int column = source.codePointCount((int) lines.getStartPosition(line), start) + 1;
                    out.append('\n').append(index).append('\t').append(rule).append('\t')
                       .append(line - offset).append('\t').append(column).append('\t')
                       .append(lines.getLineNumber(end) - offset);
                }

                @Override public Void visitBinary(BinaryTree node, Void unused) {
                    if (node.getKind() != Tree.Kind.EQUAL_TO && node.getKind() != Tree.Kind.NOT_EQUAL_TO) {
                        return super.visitBinary(node, unused);
                    }
                    ExpressionTree left = node.getLeftOperand(), right = node.getRightOperand();
                    if (comparesString(left, right) || comparesString(right, left)) {
                        int from = (int) positions.getEndPosition(unit, left);
                        int to = (int) positions.getStartPosition(unit, right);
                        // Without a token stream, skip ambiguous positions inside comments.
                        String operator = node.getKind() == Tree.Kind.EQUAL_TO ? "==" : "!=";
                        if (from >= 0 && to > from && source.substring(from, to).strip().equals(operator)) {
                            report("REL007", source.indexOf(operator, from),
                                   (int) positions.getEndPosition(unit, node) - 1);
                        }
                    }
                    return super.visitBinary(node, unused);
                }

                @Override public Void visitReturn(ReturnTree node, Void unused) {
                    // A return inside a nested method, condition or lambda is out of scope.
                    var parent = getCurrentPath().getParentPath();
                    var owner = parent.getParentPath();
                    if (owner != null && owner.getLeaf() instanceof TryTree &&
                            ((TryTree) owner.getLeaf()).getFinallyBlock() == parent.getLeaf()) {
                        int start = (int) positions.getStartPosition(unit, node);
                        if (source.startsWith("return", start)) {
                            report("REL008", start, (int) positions.getEndPosition(unit, node) - 1);
                        }
                    }
                    return super.visitReturn(node, unused);
                }

                @Override public Void visitCatch(CatchTree node, Void unused) {
                    TryTree owner = (TryTree) getCurrentPath().getParentPath().getLeaf();
                    String rule = classify(node, owner, shadowed);
                    if (rule != null) {
                        int start = (int) positions.getStartPosition(unit, node);
                        int end = (int) positions.getEndPosition(unit, node.getBlock()) - 1;
                        if (start < prefix.length() || end < start || end >= prefix.length() + code.length()
                                || !source.startsWith("catch", start) || source.charAt(end) != '}') {
                            throw new IllegalArgumentException();
                        }
                        report(rule, start, end);
                    }
                    return super.visitCatch(node, unused);
                }
            }.scan(unit, null);
            return out.toString();
        }
    }

    private static boolean comparesString(ExpressionTree literal, ExpressionTree value) {
        while (literal instanceof ParenthesizedTree) literal = ((ParenthesizedTree) literal).getExpression();
        while (value instanceof ParenthesizedTree) value = ((ParenthesizedTree) value).getExpression();
        return literal.getKind() == Tree.Kind.STRING_LITERAL &&
            (value instanceof IdentifierTree || value instanceof MemberSelectTree ||
             value instanceof MethodInvocationTree || value instanceof ArrayAccessTree);
    }

    private static boolean hasCustomInterruptionType(CompilationUnitTree unit) {
        for (ImportTree item : unit.getImports()) {
            String name = item.getQualifiedIdentifier().toString();
            if (name.endsWith(".InterruptedException") && !name.equals("java.lang.InterruptedException")) {
                return true;
            }
        }
        boolean[] declared = {false};
        new TreeScanner<Void, Void>() {
            @Override public Void visitClass(ClassTree type, Void unused) {
                if (type.getSimpleName().contentEquals("InterruptedException")) declared[0] = true;
                return super.visitClass(type, unused);
            }
        }.scan(unit, null);
        return declared[0];
    }

    private static boolean restoresInterrupt(BlockTree block) {
        if (block == null) return false;
        for (StatementTree statement : block.getStatements()) {
            if (!(statement instanceof ExpressionStatementTree)) continue;
            ExpressionTree expr = ((ExpressionStatementTree) statement).getExpression();
            if (!(expr instanceof MethodInvocationTree)) continue;
            String call = expr.toString();
            if (call.equals("Thread.currentThread().interrupt()") ||
                    call.equals("java.lang.Thread.currentThread().interrupt()")) return true;
        }
        return false;
    }

    private static String classify(CatchTree node, TryTree owner, boolean shadowed) {
        boolean interrupt = isInterrupt(node.getParameter().getType(), shadowed);
        if (interrupt && restoresInterrupt(owner.getFinallyBlock())) return null;
        String variable = node.getParameter().getName().toString();
        for (StatementTree statement : node.getBlock().getStatements()) {
            if (statement.getKind() == Tree.Kind.EMPTY_STATEMENT) continue;
            if (!interrupt) return null;
            if (statement instanceof ReturnTree) {
                ExpressionTree value = ((ReturnTree) statement).getExpression();
                if (value == null || literal(value)) continue;
            }
            if (statement instanceof ExpressionStatementTree &&
                    logging(((ExpressionStatementTree) statement).getExpression(), variable)) continue;
            // Rethrows, interrupt restoration, unknown calls and control flow are out of scope.
            return null;
        }
        return interrupt ? "REL006" : "REL005";
    }

    private static boolean isInterrupt(Tree type, boolean shadowed) {
        if (type instanceof UnionTypeTree) {
            return ((UnionTypeTree) type).getTypeAlternatives().stream().anyMatch(t -> isInterrupt(t, shadowed));
        }
        if (type instanceof AnnotatedTypeTree) return isInterrupt(((AnnotatedTypeTree) type).getUnderlyingType(), shadowed);
        String name = type.toString();
        return (!shadowed && name.equals("InterruptedException")) || name.equals("java.lang.InterruptedException");
    }

    private static boolean literal(ExpressionTree value) {
        if (value instanceof ParenthesizedTree) return literal(((ParenthesizedTree) value).getExpression());
        return value instanceof LiteralTree || (value.getKind() == Tree.Kind.UNARY_MINUS &&
            ((UnaryTree) value).getExpression() instanceof LiteralTree);
    }

    private static boolean logging(ExpressionTree expression, String variable) {
        if (!(expression instanceof MethodInvocationTree)) return false;
        MethodInvocationTree call = (MethodInvocationTree) expression;
        if (!(call.getMethodSelect() instanceof MemberSelectTree)) return false;
        MemberSelectTree select = (MemberSelectTree) call.getMethodSelect();
        String owner = select.getExpression().toString();
        String method = select.getIdentifier().toString();
        boolean known = (owner.equals(variable) && method.equals("printStackTrace")) ||
            (Set.of("System.out", "System.err", "java.lang.System.out", "java.lang.System.err").contains(owner)
                && Set.of("print", "println", "printf").contains(method)) ||
            (Set.of("log", "logger", "this.log", "this.logger").contains(owner.toLowerCase(Locale.ROOT))
                && LOG_METHODS.contains(method));
        return known && call.getArguments().stream().allMatch(arg -> simpleArgument(arg, variable));
    }

    private static boolean simpleArgument(ExpressionTree arg, String variable) {
        if (literal(arg) || arg instanceof IdentifierTree) return true;
        if (arg instanceof MemberSelectTree) return simpleArgument(((MemberSelectTree) arg).getExpression(), variable);
        if (arg.getKind() == Tree.Kind.PLUS) {
            BinaryTree sum = (BinaryTree) arg;
            return simpleArgument(sum.getLeftOperand(), variable) && simpleArgument(sum.getRightOperand(), variable);
        }
        if (arg instanceof MethodInvocationTree) {
            MethodInvocationTree getter = (MethodInvocationTree) arg;
            String name = getter.getMethodSelect().toString();
            return getter.getArguments().isEmpty() && (name.equals(variable + ".getMessage")
                || name.equals(variable + ".getLocalizedMessage") || name.equals(variable + ".toString"));
        }
        return false;
    }
}
