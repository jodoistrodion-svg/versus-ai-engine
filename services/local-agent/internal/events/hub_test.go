package events_test

import (
	"sync"
	"testing"

	"github.com/versus-ai/versus/services/local-agent/internal/events"
)

func TestHubConcurrentPublishAndSessionFiltering(t *testing.T) {
	hub := events.NewHub()

	chAll, cancelAll := hub.Subscribe("")
	defer cancelAll()
	chS1, cancelS1 := hub.Subscribe("sess-1")
	defer cancelS1()
	chS2, cancelS2 := hub.Subscribe("sess-2")
	defer cancelS2()

	if hub.SubscriberCount() != 3 {
		t.Fatalf("expected 3 subscribers, got %d", hub.SubscriberCount())
	}

	hub.Publish("test.msg", "sess-1", map[string]int{"n": 1})
	hub.Publish("test.msg", "sess-2", map[string]int{"n": 2})

	evt1 := <-chS1
	if evt1.GetSessionId() != "sess-1" {
		t.Fatalf("sess-1 subscriber got wrong session: %q", evt1.GetSessionId())
	}
	select {
	case unexpected := <-chS1:
		t.Fatalf("sess-1 subscriber should not receive sess-2 event: %+v", unexpected)
	default:
	}

	evt2 := <-chS2
	if evt2.GetSessionId() != "sess-2" {
		t.Fatalf("sess-2 subscriber got wrong session: %q", evt2.GetSessionId())
	}

	// Global subscriber receives both.
	<-chAll
	<-chAll

	// Concurrent burst + idempotent cancel must never panic or deadlock.
	var wg sync.WaitGroup
	for i := 0; i < 16; i++ {
		wg.Add(1)
		go func(id int) {
			defer wg.Done()
			ch, cancel := hub.Subscribe("burst")
			for j := 0; j < 20; j++ {
				hub.Publish("burst.tick", "burst", map[string]int{"w": id, "j": j})
			}
			cancel()
			cancel() // idempotent
			for range ch {
			}
		}(i)
	}
	wg.Wait()

	cancelAll()
	cancelS1()
	cancelS2()
	if hub.SubscriberCount() != 0 {
		t.Fatalf("expected 0 subscribers after cleanup, got %d", hub.SubscriberCount())
	}
}
