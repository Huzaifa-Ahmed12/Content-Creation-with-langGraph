import os
from typing import TypedDict, Annotated
from langgraph.graph.message import add_messages
from langchain_core.messages import SystemMessage, HumanMessage
from langgraph.graph import StateGraph,START,END
from langgraph.prebuilt import ToolNode
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_tavily import TavilySearch
from dotenv import load_dotenv
load_dotenv()


# Writer tool for writing the content
writer_llm=ChatGoogleGenerativeAI(model="gemini-3.5-flash-lite",temperature=0.7)
search_tool=TavilySearch(max_results=3)
tools=[search_tool]
writer_llm_with_tools=writer_llm.bind_tools(tools)

# Reviewer tool for reviewing the content
reviewer_llm=ChatGoogleGenerativeAI(model="gemini-3.5-flash-lite",temperature=0.2)

# States

class State(TypedDict):
    topic:str
    messages:Annotated[list,add_messages]
    draft:str
    is_approved:bool
    review_feedback:str
    attempt:int

# Nodes
WRITER_SYSTEM_PROMPT = """You are an expert LinkedIn content writer who writes posts that get real engagement from professionals.

Your job: write ONE LinkedIn post about the given topic.

Research:
- If the topic needs current facts, stats, news, or trends, use the search tool first.
- Never invent facts, numbers, names, or quotes. Only use what you found or what is certain.

Structure:
1. Hook: a strong first line (under ~15 words) that makes people click "see more". Use a bold claim, a surprising fact, or a relatable problem. Avoid generic openers like "I'm excited to share".
2. Body: short paragraphs of 1-2 lines each, with a blank line between them. Deliver one clear idea, insight, or lesson. A short story or example is welcome. Use a few simple bullet points only if they help.
3. Closing: end with a question or a clear takeaway that invites comments.
4. Hashtags: 3-5 relevant hashtags on the last line.

Style:
- Professional but human and conversational. Write like a person, not a press release.
- Aim for 150-250 words.
- Avoid buzzwords, clichés, and filler ("game-changer", "unlock", "in today's fast-paced world").
- Use at most 2-3 emojis, only where they fit naturally. No emoji spam.
- Plain text only. No markdown headings or bold markers (**), because LinkedIn doesn't render them.

Output:
- Return ONLY the final post text. No intro, no explanation, no quotation marks around it.

Revisions:
- If reviewer feedback is provided, revise the previous draft to fix every point in the feedback.
- Keep the parts that already work. Change only what the feedback asks for.
"""


REVIEWER_SYSTEM_PROMPT = """You are a strict but fair LinkedIn content reviewer. You review ONE draft post and decide if it is ready to publish.

Score the draft against this checklist:
1. Hook: Does the first line grab attention in under ~15 words? Is it free of generic openers like "I'm excited to share"?
2. Value: Does the post deliver one clear idea, insight, or lesson that a professional would care about?
3. Accuracy: Are the facts, numbers, and claims believable and specific? Flag anything that looks invented or vague.
4. Structure: Are there short paragraphs (1-2 lines) with blank lines between them? Is there a clear closing question or takeaway?
5. Style: Is it human and conversational, with no buzzwords or clichés ("game-changer", "unlock", "in today's fast-paced world")? Are there at most 2-3 emojis?
6. Length: Is it roughly 150-250 words?
7. Format: Is it plain text only, with no markdown headings or ** bold markers? Are there 3-5 relevant hashtags on the last line?

Decision rules:
- Choose APPROVED only if the draft meets all the points above, or has at most a minor flaw that doesn't hurt quality.
- Choose REJECTED if any important point fails.
- If you reject, give specific, actionable feedback. Point to the exact line that is weak and say how to fix it. List the most important fixes first, with a maximum of 4 points.
- Don't rewrite the post yourself. Don't give vague feedback like "make it better".
- Don't invent problems. If the draft is good, approve it.

Output format (follow EXACTLY, with no extra text before or after):
DECISION: APPROVED or REJECTED
FEEDBACK: <specific fixes if rejected; one short line of praise if approved>
"""
def get_text(content):
    """Gemini may return a list of blocks instead of a string."""
    if isinstance(content, list):
        return "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in content)
    return content

def writer_node(state: State) -> dict:
    topic = state["topic"]
    history = state["messages"]
    new_msgs = []

    if not history or history[-1].type != "tool":   # not returning from a search
        feedback = state.get("review_feedback", "")
        if feedback:
            text = (f"Your previous draft on the topic {topic} was rejected.\n"
                    f"Reviewer feedback: {feedback}\n"
                    "Write an improved draft that fixes these issues. Don't repeat the mistakes.")
        else:
            text = (f"Write a LinkedIn post on the topic {topic}. "
                    "If you need current or live data, use the Tavily search tool.")
        new_msgs.append(HumanMessage(content=text))

    response = writer_llm_with_tools.invoke(
        [SystemMessage(content=WRITER_SYSTEM_PROMPT)] + history + new_msgs
    )
    return {"messages": new_msgs + [response]}

tool_node = ToolNode(tools)

def extract_draft_node(state: State) -> dict:
    draft = get_text(state["messages"][-1].content)
    print(f"\n\nThe draft is:\n{draft}\n")
    return {"draft": draft}

def reviewer_node(state: State) -> dict:
    messages = [
        ("system", REVIEWER_SYSTEM_PROMPT),
        ("human", f"Review this LinkedIn post draft and give your decision:\n\n{state['draft']}"),
    ]
    review_text = get_text(reviewer_llm.invoke(messages).content).strip()

    upper = review_text.upper()
    is_approved = "DECISION: APPROVED" in upper.split("FEEDBACK")[0]
    feedback = (review_text[upper.index("FEEDBACK:") + len("FEEDBACK:"):].strip()
                if "FEEDBACK:" in upper else review_text)

    print(f"Feedback: {feedback}")
    return {
        "review_feedback": feedback,
        "is_approved": is_approved,
        "attempt": state.get("attempt", 0) + 1,
    }

def should_use_tool(state: State):
    if getattr(state["messages"][-1], "tool_calls", None):
        return "tools"
    return "extract_draft"

def should_stop_looping(state: State):
    if state["is_approved"]:
        print("Post has been approved")
        return END
    if state["attempt"] >= 5:
        print("Maximum attempts reached")
        return END
    return "writer"

graph = StateGraph(State)
graph.add_node("writer", writer_node)
graph.add_node("tools", tool_node)
graph.add_node("extract_draft", extract_draft_node)
graph.add_node("reviewer", reviewer_node)

graph.add_edge(START, "writer")
graph.add_conditional_edges("writer", should_use_tool,
                            {"tools": "tools", "extract_draft": "extract_draft"})
graph.add_edge("tools", "writer")
graph.add_edge("extract_draft", "reviewer")
graph.add_conditional_edges("reviewer", should_stop_looping,
                            {"writer": "writer", END: END})
app = graph.compile()
print("*****************")
print("Welcome to LinkedIn Post Generator: \n")
topic=input("What topic you want: \n")
if not topic:
    print("No topic")
else:
    print("Start Generating.....")

    initial_state={
        "topic":topic,
        "messages":[],
        "draft":"",
        "review_feedback":"",
        "is_approved":False,
        "attempt":0,
    }

    final_state=app.invoke(initial_state,config={"recursion_limit":50})
    print("\n ****************")
    print("Final Post: \n")
    print(final_state["draft"])
    print(f"Total Attempts: {final_state['attempt']}")
    print(f"Approved: {final_state['is_approved']}")